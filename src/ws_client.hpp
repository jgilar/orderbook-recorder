#pragma once

#include <algorithm>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <exception>
#include <iostream>
#include <optional>
#include <random>
#include <span>
#include <stdexcept>
#include <string>
#include <utility>  // Boost 1.74 uses std::exchange without including it

#include <boost/asio.hpp>
#include <boost/asio/awaitable.hpp>
#include <boost/asio/co_spawn.hpp>
#include <boost/asio/ssl.hpp>
#include <boost/asio/steady_timer.hpp>
#include <boost/asio/use_awaitable.hpp>
#include <boost/beast/core.hpp>
#include <boost/beast/http.hpp>
#include <boost/beast/ssl.hpp>
#include <boost/beast/websocket.hpp>
#include <boost/beast/websocket/ssl.hpp>

#include "config.hpp"
#include "ring.hpp"

namespace recorder {

namespace asio = boost::asio;
namespace beast = boost::beast;
namespace http = boost::beast::http;
namespace ssl = boost::asio::ssl;
namespace websocket = boost::beast::websocket;

// Keeps one connection open and puts every message in the ring, as one line with the time
// it arrived. If the feed has a snapshot, it goes in the ring too, as one more line.
// Everything here runs in the thread that calls run(); only stop() can be called
// from another one.
class WsClient {
public:
    WsClient(const Config& cfg, SpscRing& ring)
        : cfg_(cfg),
          ring_(ring),
          tls_(ssl::context::tls_client),
          signals_(io_, SIGINT, SIGTERM) {
        SSL_CTX_set_min_proto_version(tls_.native_handle(), TLS1_2_VERSION);
        tls_.set_default_verify_paths();
        tls_.set_verify_mode(ssl::verify_peer);
    }

    // Returns after SIGINT, SIGTERM or stop().
    void run() {
        const auto rethrow = [](std::exception_ptr e) {
            if (e) std::rethrow_exception(e);
        };
        signals_.async_wait([this](const boost::system::error_code& ec, int) {
            if (!ec) stop();
        });
        asio::co_spawn(io_, connect_for_ever(), rethrow);
        asio::co_spawn(io_, report_for_ever(), rethrow);
        if (cfg_.data_timeout.count() > 0) asio::co_spawn(io_, watch_for_ever(), rethrow);
        if (cfg_.snapshot) asio::co_spawn(io_, snapshot_for_ever(), rethrow);
        io_.run();
        report();
    }

    void stop() { io_.stop(); }

private:
    using Clock = std::chrono::steady_clock;
    static constexpr const char* kUserAgent = "orderbook-recorder/1.0";
    static constexpr std::chrono::seconds kConnectTimeout{10};
    static constexpr std::chrono::seconds kReportInterval{60};
    static constexpr std::chrono::seconds kSnapshotDelay{5};
    static constexpr std::chrono::seconds kSnapshotRetry{30};

    const Config& cfg_;
    SpscRing& ring_;
    ssl::context tls_;
    asio::io_context io_;
    asio::signal_set signals_;

    std::uint64_t messages_{0};
    std::uint64_t bytes_{0};
    std::uint64_t connections_{0};
    beast::tcp_stream* open_{nullptr};  // the connection, only while it is subscribed
    Clock::time_point last_message_{};
    std::optional<Clock::time_point> receiving_since_;  // first message of this connection
    Clock::duration stalled_{};  // time spent waiting for room in the ring

    void report() const {
        std::cerr << "[stats] connections=" << connections_ << " messages=" << messages_
                  << " bytes=" << bytes_ << " stalled_ms="
                  << std::chrono::duration_cast<std::chrono::milliseconds>(stalled_).count()
                  << '\n';
    }

    asio::awaitable<void> report_for_ever() {
        asio::steady_timer timer(io_);
        for (;;) {
            timer.expires_after(kReportInterval);
            co_await timer.async_wait(asio::use_awaitable);
            report();
        }
    }

    asio::awaitable<void> connect_for_ever() {
        std::mt19937_64 random{std::random_device{}()};
        asio::steady_timer timer(io_);
        auto backoff = cfg_.backoff_initial;
        for (;;) {
            const auto started = Clock::now();
            try {
                co_await session();
            } catch (const std::exception& e) {
                std::cerr << "[ws] connection lost: " << e.what() << '\n';
            }
            open_ = nullptr;
            receiving_since_.reset();
            // Only a connection that lasted resets the wait. A server that accepts and
            // then hangs up is refusing us: it must see fewer attempts, not more.
            if (Clock::now() - started > cfg_.backoff_max) backoff = cfg_.backoff_initial;

            std::uniform_int_distribution<std::int64_t> jitter(0, backoff.count() / 5);
            const auto wait = backoff + std::chrono::milliseconds(jitter(random));
            std::cerr << "[ws] next attempt in " << wait.count() << " ms\n";
            timer.expires_after(wait);
            co_await timer.async_wait(asio::use_awaitable);
            backoff = std::min(backoff * 2, cfg_.backoff_max);
        }
    }

    // A server can go on answering pings and send no data. Closing the socket makes the
    // read of session() fail, and it connects again like after any other cut.
    asio::awaitable<void> watch_for_ever() {
        asio::steady_timer timer(io_);
        for (;;) {
            timer.expires_after(std::chrono::seconds(1));
            co_await timer.async_wait(asio::use_awaitable);
            if (open_ == nullptr || Clock::now() - last_message_ < cfg_.data_timeout) continue;
            std::cerr << "[ws] no messages for " << cfg_.data_timeout.count() << " s\n";
            std::exchange(open_, nullptr)->close();
        }
    }

    // A feed of changes says nothing about the orders that were there before, nor about what
    // changed during a disconnection. So a snapshot is needed after every connection, and
    // only once the changes are arriving: asked for earlier, it could leave a gap between both.
    asio::awaitable<void> snapshot_for_ever() {
        asio::steady_timer timer(io_);
        std::uint64_t connection = 0;  // the one that has its snapshot
        Clock::time_point next{};
        for (;;) {
            timer.expires_after(std::chrono::seconds(1));
            co_await timer.async_wait(asio::use_awaitable);
            const auto now = Clock::now();
            if (!receiving_since_ || now - *receiving_since_ < kSnapshotDelay) continue;
            if (connection == connections_ && now < next) continue;

            const auto current = connections_;
            bool saved = false;
            try {
                co_await download(*cfg_.snapshot);
                saved = true;
            } catch (const std::exception& e) {
                std::cerr << "[snapshot] failed: " << e.what() << '\n';
            }
            if (saved) {
                std::cerr << "[snapshot] saved\n";
                connection = current;
                next = now + cfg_.snapshot_interval;
            } else {
                timer.expires_after(kSnapshotRetry);
                co_await timer.async_wait(asio::use_awaitable);
            }
        }
    }

    asio::awaitable<void> download(const Url& url) {
        beast::ssl_stream<beast::tcp_stream> tls(io_, tls_);
        co_await connect(tls, url);
        auto& tcp = beast::get_lowest_layer(tls);
        tcp.expires_after(kConnectTimeout);

        http::request<http::empty_body> request(http::verb::get, url.target, 11);
        request.set(http::field::host, url.host + ":" + url.port);
        request.set(http::field::user_agent, kUserAgent);
        request.set(http::field::connection, "close");
        co_await http::async_write(tls, request, asio::use_awaitable);

        beast::flat_buffer buffer;
        http::response_parser<http::basic_dynamic_body<beast::flat_buffer>> response;
        response.body_limit(cfg_.max_message_bytes);
        co_await http::async_read(tls, buffer, response, asio::use_awaitable);
        if (response.get().result() != http::status::ok) {
            throw std::runtime_error("HTTP status " +
                                     std::to_string(response.get().result_int()));
        }
        co_await store(response.get().body());
    }

    // Tries every address of the server, each with its own time limit: the first one may
    // not answer (an IPv6 address without a route, for example) while the next one works.
    asio::awaitable<void> connect(beast::ssl_stream<beast::tcp_stream>& tls, const Url& url) {
        // verify_peer checks who signed the certificate, not whose it is. Without this
        // line, a valid certificate for any other domain would be accepted.
        tls.set_verify_callback(ssl::host_name_verification(url.host));
        if (SSL_set_tlsext_host_name(tls.native_handle(), url.host.c_str()) != 1) {
            throw std::runtime_error("cannot set the TLS server name");
        }

        auto& tcp = beast::get_lowest_layer(tls);
        asio::ip::tcp::resolver resolver(io_);
        const auto addresses =
            co_await resolver.async_resolve(url.host, url.port, asio::use_awaitable);
        boost::system::error_code error;
        for (const auto& address : addresses) {
            tcp.close();
            tcp.expires_after(kConnectTimeout);
            co_await tcp.async_connect(address.endpoint(),
                                       asio::redirect_error(asio::use_awaitable, error));
            if (!error) break;
        }
        if (error) throw boost::system::system_error(error);
        tcp.expires_after(kConnectTimeout);
        co_await tls.async_handshake(ssl::stream_base::client, asio::use_awaitable);
    }

    // One connection, until it fails. Never returns normally.
    asio::awaitable<void> session() {
        const auto& [host, port, target] = cfg_.url;

        websocket::stream<beast::ssl_stream<beast::tcp_stream>> ws(io_, tls_);
        co_await connect(ws.next_layer(), cfg_.url);
        // From here on, the WebSocket layer has its own timeouts.
        beast::get_lowest_layer(ws).expires_never();

        // By default a client waits for ever on a connection that went silent. Ping the
        // server when it is quiet, and give up if it does not answer.
        auto timeouts = websocket::stream_base::timeout::suggested(beast::role_type::client);
        timeouts.idle_timeout = cfg_.idle_timeout;
        timeouts.keep_alive_pings = true;
        ws.set_option(timeouts);
        ws.set_option(websocket::stream_base::decorator([](websocket::request_type& request) {
            request.set(http::field::user_agent, kUserAgent);
        }));
        ws.read_message_max(0);  // the limit is the size of the buffer below
        co_await ws.async_handshake(host + ":" + port, target, asio::use_awaitable);

        ++connections_;
        last_message_ = Clock::now();
        open_ = &beast::get_lowest_layer(ws);
        std::cerr << "[ws] connected to " << host << '\n';
        for (const auto& message : cfg_.subscribe) {
            co_await ws.async_write(asio::buffer(message), asio::use_awaitable);
        }

        beast::flat_buffer buffer(cfg_.max_message_bytes + 1);  // the last byte: too large
        for (;;) {
            boost::system::error_code error;
            co_await ws.async_read(buffer, asio::redirect_error(asio::use_awaitable, error));
            if (error == websocket::error::buffer_overflow ||
                buffer.size() > cfg_.max_message_bytes) {
                throw std::runtime_error("message larger than MAX_MESSAGE_BYTES");
            }
            if (error) throw boost::system::system_error(error);
            if (!ws.got_text()) throw std::runtime_error("binary messages are not supported");
            co_await store(buffer);
            buffer.clear();
            last_message_ = Clock::now();
            if (!receiving_since_) receiving_since_ = Clock::now();
        }
    }

    // {"received_us":<microseconds since 1970>,"message":<what the server sent>}
    asio::awaitable<void> store(const beast::flat_buffer& buffer) {
        const auto received = std::chrono::duration_cast<std::chrono::microseconds>(
            std::chrono::system_clock::now().time_since_epoch());
        std::string text = "{\"received_us\":" + std::to_string(received.count()) + ",\"message\":";
        text.append(static_cast<const char*>(buffer.cdata().data()), buffer.size());
        // One message, one line. In JSON a raw line break can only be white space
        // between tokens, so replacing it does not change the content.
        std::replace_if(
            text.begin(), text.end(), [](char c) { return c == '\n' || c == '\r'; }, ' ');
        text += "}\n";

        const auto line = std::as_bytes(std::span(text));
        if (!ring_.try_push(line)) {
            // The writer is behind. Not reading makes TCP slow the server down, which
            // is better than dropping messages without anybody noticing.
            const auto started = Clock::now();
            asio::steady_timer timer(io_);
            do {
                timer.expires_after(std::chrono::milliseconds(1));
                co_await timer.async_wait(asio::use_awaitable);
            } while (!ring_.try_push(line));
            stalled_ += Clock::now() - started;
        }
        ++messages_;
        bytes_ += line.size();
    }
};

}  // namespace recorder

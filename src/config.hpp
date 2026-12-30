#pragma once

#include <charconv>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <system_error>
#include <vector>

namespace recorder {

struct Url {
    std::string host;
    std::string port;
    std::string target;  // always starts with '/'
};

// The scheme is wss:// or https://: there is no plain-text mode and no switch to turn
// certificate checks off.
inline Url parse_url(const std::string& name, std::string_view scheme, std::string_view url) {
    if (!url.starts_with(scheme)) {
        throw std::invalid_argument(name + " must start with " + std::string(scheme));
    }
    url.remove_prefix(scheme.size());
    const auto slash = url.find('/');
    const std::string_view authority = url.substr(0, slash);
    const auto colon = authority.find(':');

    Url out;
    out.host = authority.substr(0, colon);
    out.port = colon == std::string_view::npos ? "443" : authority.substr(colon + 1);
    out.target = slash == std::string_view::npos ? "/" : url.substr(slash);
    if (out.host.empty() || out.port.empty() ||
        out.port.find_first_not_of("0123456789") != std::string::npos) {
        throw std::invalid_argument(name + " must look like " + std::string(scheme) +
                                    "host[:port][/path]");
    }
    return out;
}

// Room in the queue for what is added to each message: see WsClient::store().
inline constexpr std::size_t kLineOverhead = 64;

struct Config {
    Url url;
    std::vector<std::string> subscribe;  // sent in order after every connection
    std::optional<Url> snapshot;         // downloaded after every connection and on a timer
    std::chrono::seconds snapshot_interval;
    std::string output_dir;
    std::string file_prefix;
    std::size_t ring_bytes;
    std::size_t max_message_bytes;
    int zstd_level;
    std::chrono::seconds flush_interval;
    std::chrono::seconds idle_timeout;
    std::chrono::seconds data_timeout;  // 0: never
    std::chrono::milliseconds backoff_initial;
    std::chrono::milliseconds backoff_max;

    static Config from_env() {
        Config c;
        c.url = parse_url("WS_URL", "wss://", env("WS_URL", ""));
        if (const auto path = env("WS_SUBSCRIBE_FILE", ""); !path.empty()) {
            c.subscribe = read_lines(path);
        }
        // Not every feed needs a snapshot, so the file may not exist.
        if (const auto path = env("SNAPSHOT_URL_FILE", ""); std::filesystem::exists(path)) {
            c.snapshot = parse_url("SNAPSHOT_URL_FILE", "https://", read_lines(path).front());
        }
        c.snapshot_interval =
            std::chrono::seconds(env_number("SNAPSHOT_INTERVAL_S", 3600, 1, 86'400));
        c.output_dir = env("OUTPUT_DIR", "/data");
        c.file_prefix = env("FILE_PREFIX", "feed");
        if (c.file_prefix.find('/') != std::string::npos) {
            throw std::invalid_argument("FILE_PREFIX must not contain '/'");
        }
        c.ring_bytes = env_number("RING_BYTES", 64 << 20, 1 << 12, 1 << 30);
        c.max_message_bytes = env_number("MAX_MESSAGE_BYTES", 1 << 20, 1 << 10, 1 << 28);
        c.zstd_level = static_cast<int>(env_number("ZSTD_LEVEL", 3, 1, 19));
        c.flush_interval = std::chrono::seconds(env_number("FLUSH_INTERVAL_S", 5, 1, 3600));
        c.idle_timeout = std::chrono::seconds(env_number("IDLE_TIMEOUT_S", 30, 2, 3600));
        c.data_timeout = std::chrono::seconds(env_number("DATA_TIMEOUT_S", 0, 0, 86'400));
        c.backoff_initial =
            std::chrono::milliseconds(env_number("RECONNECT_INITIAL_MS", 200, 10, 60'000));
        c.backoff_max =
            std::chrono::milliseconds(env_number("RECONNECT_MAX_MS", 30'000, 10, 600'000));

        if ((c.ring_bytes & (c.ring_bytes - 1)) != 0) {
            throw std::invalid_argument("RING_BYTES must be a power of two");
        }
        // A message that can never fit would block the reader for ever.
        if (c.max_message_bytes + kLineOverhead > c.ring_bytes) {
            throw std::invalid_argument("MAX_MESSAGE_BYTES must be at least 64 bytes "
                                        "smaller than RING_BYTES");
        }
        return c;
    }

private:
    static std::string env(const char* key, const char* fallback) {
        const char* value = std::getenv(key);
        return value != nullptr && *value != '\0' ? value : fallback;
    }

    static std::size_t env_number(const char* key, std::size_t fallback, std::size_t min,
                                  std::size_t max) {
        const std::string text = env(key, "");
        if (text.empty()) return fallback;
        std::size_t value = 0;
        const auto [end, error] =
            std::from_chars(text.data(), text.data() + text.size(), value);
        if (error != std::errc{} || end != text.data() + text.size() || value < min ||
            value > max) {
            throw std::invalid_argument(std::string(key) + " must be a number between " +
                                        std::to_string(min) + " and " + std::to_string(max));
        }
        return value;
    }

    static std::vector<std::string> read_lines(const std::string& path) {
        std::ifstream file(path);
        if (!file) throw std::invalid_argument("cannot open " + path);
        std::vector<std::string> lines;
        for (std::string line; std::getline(file, line);) {
            if (line.ends_with('\r')) line.pop_back();
            if (!line.empty()) lines.push_back(line);
        }
        if (lines.empty()) throw std::invalid_argument(path + " is empty");
        return lines;
    }
};

}  // namespace recorder

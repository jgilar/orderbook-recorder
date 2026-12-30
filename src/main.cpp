// Records a WebSocket feed to daily .jsonl.zst files.
//
//   network thread (WsClient) --> SpscRing --> writer thread (ZstWriter) --> disk

#include <chrono>
#include <cstddef>
#include <exception>
#include <iostream>
#include <stop_token>
#include <thread>
#include <vector>

#include "config.hpp"
#include "ring.hpp"
#include "ws_client.hpp"
#include "zst_writer.hpp"

namespace {

using namespace recorder;

// Moves bytes from the ring to the writer until asked to stop, and then until the
// ring is empty.
void drain(SpscRing& ring, ZstWriter& writer, const std::stop_token& stop) {
    std::vector<std::byte> chunk(256 * 1024);
    for (;;) {
        const bool stopping = stop.stop_requested();  // must be read before the ring
        const std::size_t n = ring.try_pop(chunk);
        writer.write({chunk.data(), n});
        writer.tick();
        if (n == 0) {
            if (stopping) break;
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
    }
    writer.close();
}

}  // namespace

int main() {
    try {
        const Config cfg = Config::from_env();
        SpscRing ring(cfg.ring_bytes);
        ZstWriter writer(cfg);
        WsClient client(cfg, ring);

        std::exception_ptr writer_error;
        std::jthread writer_thread([&](const std::stop_token& stop) {
            try {
                drain(ring, writer, stop);
            } catch (...) {
                // Nobody empties the ring any more: end the process instead of staying
                // up and connected without saving anything.
                writer_error = std::current_exception();
                client.stop();
            }
        });

        client.run();
        writer_thread.request_stop();
        writer_thread.join();
        if (writer_error) std::rethrow_exception(writer_error);
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "[fatal] " << e.what() << '\n';
        return 1;
    }
}

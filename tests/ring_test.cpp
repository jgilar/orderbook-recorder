// One thread pushes, the other pops, through a ring much smaller than the data.
//
// On x86 a missing memory barrier can go unnoticed here. ThreadSanitizer reports it, but
// only if it can see the copies: without -fno-builtin-memcpy it can miss them and report
// nothing. In Docker, setarch -R needs --security-opt seccomp=unconfined.
//   g++ -std=c++20 -g -O1 -fno-builtin-memcpy -fsanitize=thread tests/ring_test.cpp -o ring_tsan
//   setarch -R ./ring_tsan

#include <cstddef>
#include <cstdint>
#include <iostream>
#include <thread>
#include <vector>

#include "../src/ring.hpp"

int main() {
    constexpr std::uint64_t total = 5'000'000;
    recorder::SpscRing ring(1024);

    std::jthread producer([&] {
        std::vector<std::byte> message;
        for (std::uint64_t sent = 0; sent < total;) {
            message.resize(1 + sent % 300);  // sizes that do not divide the capacity
            for (std::size_t i = 0; i < message.size(); ++i) {
                message[i] = static_cast<std::byte>((sent + i) % 251);
            }
            while (!ring.try_push(message)) std::this_thread::yield();
            sent += message.size();
        }
    });

    std::vector<std::byte> out(777);
    for (std::uint64_t seen = 0; seen < total;) {
        const std::size_t n = ring.try_pop(out);
        if (n == 0) std::this_thread::yield();
        for (std::size_t i = 0; i < n; ++i, ++seen) {
            if (out[i] != static_cast<std::byte>(seen % 251)) {
                std::cerr << "wrong byte at " << seen << '\n';
                std::_Exit(1);
            }
        }
    }
    std::cout << "ring: ok\n";
}

#pragma once

#include <algorithm>
#include <atomic>
#include <cstddef>
#include <cstring>
#include <memory>
#include <span>

namespace recorder {

// Byte queue between exactly one producer thread and one consumer thread.
//
// The two cursors only ever grow; the position in the buffer is `cursor & mask`,
// so the capacity must be a power of two. Each side publishes its own cursor with
// `release` after touching the bytes, and reads the other one with `acquire` before
// touching them: that pair is what makes the copied bytes visible to the other thread.
class SpscRing {
public:
    explicit SpscRing(std::size_t capacity)
        : capacity_(capacity),
          mask_(capacity - 1),
          buffer_(std::make_unique<std::byte[]>(capacity)) {}

    // All or nothing: a message is never left half written.
    bool try_push(std::span<const std::byte> data) noexcept {
        const std::size_t head = head_.load(std::memory_order_relaxed);
        const std::size_t tail = tail_.load(std::memory_order_acquire);
        if (data.size() > capacity_ - (head - tail)) return false;

        const std::size_t position = head & mask_;
        const std::size_t first = std::min(data.size(), capacity_ - position);
        std::memcpy(buffer_.get() + position, data.data(), first);
        std::memcpy(buffer_.get(), data.data() + first, data.size() - first);
        head_.store(head + data.size(), std::memory_order_release);
        return true;
    }

    // Takes up to out.size() bytes; it can cut a message in two.
    std::size_t try_pop(std::span<std::byte> out) noexcept {
        const std::size_t tail = tail_.load(std::memory_order_relaxed);
        const std::size_t head = head_.load(std::memory_order_acquire);
        const std::size_t count = std::min(head - tail, out.size());

        const std::size_t position = tail & mask_;
        const std::size_t first = std::min(count, capacity_ - position);
        std::memcpy(out.data(), buffer_.get() + position, first);
        std::memcpy(out.data() + first, buffer_.get(), count - first);
        tail_.store(tail + count, std::memory_order_release);
        return count;
    }

private:
    const std::size_t capacity_;
    const std::size_t mask_;
    std::unique_ptr<std::byte[]> buffer_;

    // On separate cache lines, so that the threads do not slow each other down.
    alignas(64) std::atomic<std::size_t> head_{0};  // written by the producer
    alignas(64) std::atomic<std::size_t> tail_{0};  // written by the consumer
};

}  // namespace recorder

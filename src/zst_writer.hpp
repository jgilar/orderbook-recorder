#pragma once

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstddef>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <memory>
#include <span>
#include <stdexcept>
#include <string>
#include <system_error>
#include <utility>
#include <vector>

#include <fcntl.h>
#include <unistd.h>

#include <zstd.h>

#include "config.hpp"

namespace recorder {

// Writes lines to one zstd file per UTC day.
//
// A file is a series of closed zstd frames. Every flush interval the open frame is
// closed and forced to the disk, so killing the process or losing the power only loses
// what came after the last flush. A file is called *.part while it grows and gets its
// final name when it is complete: whoever copies *.zst never takes a half-written file.
class ZstWriter {
public:
    explicit ZstWriter(const Config& cfg)
        : dir_(cfg.output_dir),
          prefix_(cfg.file_prefix),
          flush_interval_(cfg.flush_interval),
          zstd_(ZSTD_createCCtx()),
          out_(ZSTD_CStreamOutSize()) {
        if (!zstd_) throw std::runtime_error("ZSTD_createCCtx failed");
        check(ZSTD_CCtx_setParameter(zstd_.get(), ZSTD_c_compressionLevel, cfg.zstd_level));
        check(ZSTD_CCtx_setParameter(zstd_.get(), ZSTD_c_checksumFlag, 1));
        std::filesystem::create_directories(dir_);
    }

    ZstWriter(const ZstWriter&) = delete;
    ZstWriter& operator=(const ZstWriter&) = delete;

    // Does not publish the file: after an error it must stay as *.part. If it is empty it
    // is deleted: with a full disk, every new attempt would leave another one.
    ~ZstWriter() {
        if (fd_ < 0) return;
        if (::lseek(fd_, 0, SEEK_END) == 0) ::unlink(part_path().c_str());
        ::close(fd_);
    }

    void write(std::span<const std::byte> data) {
        if (data.empty()) return;
        if (fd_ >= 0 && today() != file_day_) {
            // Midnight can fall in the middle of a line: the old file keeps the rest.
            if (!at_line_start_) {
                const auto newline = std::find(data.begin(), data.end(), std::byte{'\n'});
                const auto rest = std::min<std::size_t>(newline - data.begin() + 1, data.size());
                compress(data.first(rest));
                data = data.subspan(rest);
            }
            if (at_line_start_) close();
        }
        if (data.empty()) return;
        if (fd_ < 0) open();
        compress(data);
    }

    // To be called often, also when there is no data: a quiet feed must be flushed
    // and rotated on time too.
    void tick() {
        if (fd_ < 0) return;
        if (at_line_start_ && today() != file_day_) {
            close();
        } else if (frame_open_ && Clock::now() - last_flush_ >= flush_interval_) {
            end_frame();
        }
    }

    void close() {
        if (fd_ < 0) return;
        if (frame_open_) end_frame();
        if (::close(std::exchange(fd_, -1)) != 0) fail("close");
        std::filesystem::rename(part_path(), path_);
        sync_folder();
    }

private:
    using Clock = std::chrono::steady_clock;

    struct FreeZstd {
        void operator()(ZSTD_CCtx* ctx) const noexcept { ZSTD_freeCCtx(ctx); }
    };

    std::filesystem::path dir_;
    std::string prefix_;
    std::chrono::seconds flush_interval_;
    std::unique_ptr<ZSTD_CCtx, FreeZstd> zstd_;
    std::vector<std::byte> out_;

    int fd_{-1};
    std::filesystem::path path_;
    std::chrono::sys_days file_day_{};
    bool frame_open_{false};
    bool at_line_start_{true};
    Clock::time_point last_flush_{};

    [[noreturn]] static void fail(const char* what) {
        throw std::system_error(errno, std::system_category(), what);
    }

    static void check(std::size_t code) {
        if (ZSTD_isError(code)) {
            throw std::runtime_error(std::string("zstd: ") + ZSTD_getErrorName(code));
        }
    }

    static std::chrono::sys_days today() {
        return std::chrono::floor<std::chrono::days>(std::chrono::system_clock::now());
    }

    std::filesystem::path part_path() const { return path_.string() + ".part"; }

    // 20260131T235959.999Z: sorting the names sorts the files by time.
    static std::string utc(std::chrono::sys_time<std::chrono::milliseconds> time) {
        const std::time_t seconds = std::chrono::system_clock::to_time_t(time);
        std::tm parts{};
        ::gmtime_r(&seconds, &parts);
        char text[32];
        const auto n = std::strftime(text, sizeof(text), "%Y%m%dT%H%M%S", &parts);
        std::snprintf(text + n, sizeof(text) - n, ".%03dZ",
                      static_cast<int>(time.time_since_epoch().count() % 1000));
        return text;
    }

    void open() {
        auto start =
            std::chrono::floor<std::chrono::milliseconds>(std::chrono::system_clock::now());
        file_day_ = std::chrono::floor<std::chrono::days>(start);

        // The name must be new: starting again never overwrites a previous file. Creating
        // the *.part with O_EXCL reserves the name; the final one is checked after that.
        for (;; start += std::chrono::milliseconds(1)) {
            path_ = dir_ / (prefix_ + "-" + utc(start) + ".jsonl.zst");
            fd_ = ::open(part_path().c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
            if (fd_ < 0 && errno != EEXIST) fail("open");
            if (fd_ < 0) continue;
            if (!std::filesystem::exists(path_)) break;
            ::close(std::exchange(fd_, -1));
            std::filesystem::remove(part_path());
        }
        sync_folder();
        last_flush_ = Clock::now();
    }

    // The name of a file is saved in its folder, not in the file.
    void sync_folder() const {
        const int folder = ::open(dir_.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
        if (folder < 0) fail("open folder");
        const int result = ::fsync(folder);
        ::close(folder);
        if (result != 0) fail("fsync folder");
    }

    void compress(std::span<const std::byte> data) {
        if (data.empty()) return;
        ZSTD_inBuffer in{data.data(), data.size(), 0};
        while (in.pos < in.size) step(in, ZSTD_e_continue);
        frame_open_ = true;
        at_line_start_ = data.back() == std::byte{'\n'};
    }

    void end_frame() {
        ZSTD_inBuffer in{nullptr, 0, 0};
        while (step(in, ZSTD_e_end) != 0) {
        }
        if (::fdatasync(fd_) != 0) fail("fdatasync");
        frame_open_ = false;
        last_flush_ = Clock::now();
    }

    std::size_t step(ZSTD_inBuffer& in, ZSTD_EndDirective mode) {
        ZSTD_outBuffer out{out_.data(), out_.size(), 0};
        const std::size_t remaining = ZSTD_compressStream2(zstd_.get(), &out, &in, mode);
        check(remaining);
        write_all({out_.data(), out.pos});
        return remaining;
    }

    // A full disk shows up here, as an error that can be handled.
    void write_all(std::span<const std::byte> data) {
        while (!data.empty()) {
            const ssize_t n = ::write(fd_, data.data(), data.size());
            if (n < 0 && errno == EINTR) continue;
            if (n < 0) fail("write");
            data = data.subspan(static_cast<std::size_t>(n));
        }
    }
};

}  // namespace recorder

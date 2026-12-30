// Loaded into the program with LD_PRELOAD, to see what it asks of the disk and to make the
// disk fail. FAIL_CLOSE=1: closing a *.part reports an error, as a network disk can do.
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <string_view>

#include <dlfcn.h>
#include <unistd.h>

template <typename... Args>
static int real(const char* name, Args... args) {
    return reinterpret_cast<int (*)(Args...)>(::dlsym(RTLD_NEXT, name))(args...);
}

extern "C" int fdatasync(int fd) {
    std::fputs("[disk] data forced\n", stderr);
    return real("fdatasync", fd);
}

extern "C" int fsync(int fd) {
    std::fputs("[disk] folder forced\n", stderr);
    return real("fsync", fd);
}

extern "C" int close(int fd) {
    char link[64];
    char path[4096];
    std::snprintf(link, sizeof(link), "/proc/self/fd/%d", fd);
    const ssize_t size = ::readlink(link, path, sizeof(path));
    const int result = real("close", fd);
    if (std::getenv("FAIL_CLOSE") == nullptr || size < 0) return result;
    if (!std::string_view(path, static_cast<std::size_t>(size)).ends_with(".part")) return result;
    errno = EIO;
    return -1;
}

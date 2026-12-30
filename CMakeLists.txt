cmake_minimum_required(VERSION 3.20)
project(orderbook-recorder LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release)
endif()

find_package(Boost 1.74 REQUIRED)  # headers only: Asio and Beast
find_package(OpenSSL REQUIRED)
find_package(Threads REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(ZSTD REQUIRED IMPORTED_TARGET libzstd)

add_executable(recorder src/main.cpp)
target_link_libraries(recorder PRIVATE
    Boost::headers OpenSSL::SSL OpenSSL::Crypto PkgConfig::ZSTD Threads::Threads)
target_compile_options(recorder PRIVATE -Wall -Wextra -Wpedantic)

# The program parses data from the network: keep the cheap run-time checks on.
target_compile_options(recorder PRIVATE -fstack-protector-strong)
target_compile_definitions(recorder PRIVATE _GLIBCXX_ASSERTIONS)

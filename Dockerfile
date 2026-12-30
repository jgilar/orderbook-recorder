FROM debian:bookworm-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
        cmake g++ libboost-dev libssl-dev libzstd-dev ninja-build pkg-config && \
    rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY CMakeLists.txt ./
COPY src src
RUN cmake -S . -B build -G Ninja && cmake --build build

FROM build AS tests
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates faketime openssl python3-pytest python3-websockets zstd && \
    rm -rf /var/lib/apt/lists/*
COPY tools tools
COPY tests tests
RUN g++ -std=c++20 -O2 -Wall -Wextra tests/ring_test.cpp -o build/ring_test && \
    g++ -std=c++20 -O2 -Wall -Wextra -shared -fPIC tests/faults.cpp -o build/faults.so
CMD ["sh", "-c", "build/ring_test && pytest-3 -q -p no:cacheprovider tests"]

FROM debian:bookworm-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates libssl3 libstdc++6 libzstd1 && \
    rm -rf /var/lib/apt/lists/* && \
    useradd --system --uid 1001 --no-create-home --shell /usr/sbin/nologin recorder && \
    install -d -o recorder /data
COPY --from=build /src/build/recorder /usr/local/bin/recorder
USER recorder
VOLUME /data
CMD ["recorder"]

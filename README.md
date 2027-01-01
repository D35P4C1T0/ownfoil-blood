# Ownfoil in Blood

A pre-release port of [ownfoil-rs 0.4.2](https://github.com/D35P4C1T0/ownfoil-rs/tree/fadb733d1b6723d75b562579c9a7ce44d05ad01d). It serves a local library over HTTP, with a browser administrator interface, Tinfoil and CyberFoil shop responses, Sphaira listings, GraphQL and range downloads.

**Use a disposable library for evaluation.** Read the [release matrix](docs/release.md) and [backup rehearsal](docs/backup.md) before migrating. Encrypted game archives and signature verification are unsupported. Conversion is limited to plaintext fixtures up to 64 MiB. Keep automatic update deletion off for unverified files.

## Start on Linux amd64

From source, install Blood 0.0.28, Clang 16 or newer and the OpenSSL development headers. Build on a compatible Linux x86-64-v3 host. See [the implementation plan](IMPLEMENTATION.md) for the locked dependencies and test environment.

```sh
export PATH="$HOME/.blood/bin:$PATH"
blood pkg fetch
blood --frozen check
blood --frozen test
blood --frozen build
```

With a prebuilt archive, check the accompanying SHA-256 file before extracting it. Use a trusted distribution channel for both files. The checksum detects damage and does not establish authorship.

```sh
sha256sum -c ownfoil-blood-linux-amd64.tar.gz.sha256
tar -xzf ownfoil-blood-linux-amd64.tar.gz
cd ownfoil-blood-linux-amd64
```

The runtime needs glibc and OpenSSL 3. Optional remote refreshes also need /usr/bin/curl and CA certificates. Run from a private working directory. The server stores local state in data/ and config/ relative to that directory.

```sh
umask 077
mkdir -p library
OWNFOIL_INSECURE_ADMIN_COOKIE=true OWNFOIL_DISCOVERY=false \
  ./ownfoil --bind 127.0.0.1:8465 -l ./library
```

Open [the login page](http://127.0.0.1:8465/login) and immediately create the first administrator. Keep the cookie override confined to loopback HTTP. Keep the server private and use HTTPS with secure cookies before allowing remote access. The first visitor can claim an uninitialized instance. Protect the entire working directory and keep it outside the library.

Failed Basic authentication for scrypt accounts is rate limited per user. After five failures, observe the `Retry-After` header. Keep proxy limits in place for public routes and other credentials. [Backup and migration](docs/backup.md) covers legacy per-client host bindings, local media settings and override precedence.

## Docker Compose

The Dockerfile packages an existing Linux amd64 binary. Build it first or extract the archive above. Compose binds only to host loopback, disables discovery and mounts the library read-only. UID 10001 in the container needs directory traversal and file read access. Use a dedicated test library. The default read-only mount prevents organization, deletion and conversions.

```sh
mkdir -p library
docker compose config --quiet
OWNFOIL_INSECURE_ADMIN_COOKIE=true docker compose up --build -d
docker compose ps
docker compose down
```

Open the same login page while the service is running. Set OWNFOIL_LIBRARY to an absolute path or OWNFOIL_PORT to change the host port. Use the same Compose project name across upgrades. The named config and data volumes survive ordinary shutdown. **Removing volumes deletes state.** Back up both volumes with the server stopped. When using HTTPS, omit the insecure-cookie override.

## Validate and package from source

Run `blood --frozen lint` and review the known public API warnings in the matrix. Prepare the pinned Rust checkout and binary as described in [IMPLEMENTATION.md](IMPLEMENTATION.md), then run the following from the repository root. The full regression script requires Linux, Python 3, Node 26, Rust and free loopback ports. The container tests use disposable state. The Docker variant builds an image and removes its own test project and volumes.

```sh
scripts/regression.sh
scripts/package.sh
python3 tests/container.py
python3 tests/container.py --docker
```

The first container test uses Bubblewrap with host runtime libraries. The second requires Docker Engine and Compose. The package script includes the executable, license, container configuration and documentation. It excludes application state and credentials. See the [scan](docs/scans.md), [response](docs/responses.md) and [delivery](docs/delivery.md) reports for measurement commands and limitations.

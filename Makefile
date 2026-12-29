# Short names for what is typed often. Each runs one command, and the README and CONTRIBUTING
# say what they do. `make` alone lists them.

.DEFAULT_GOAL := help
.PHONY: help up test desktop-dev desktop-test desktop-linux desktop-app

# The container sees the app, the texts it embeds and the version it has to have, and nothing
# else of this folder.
LINUX_IMAGE = docker build -q -t mela-company-desk-linux - < desktop/Dockerfile.linux
LINUX = docker run --rm \
	-v "$(CURDIR)/desktop":/src/desktop \
	-v "$(CURDIR)/src/mela_company_desk/i18n":/src/src/mela_company_desk/i18n:ro \
	-v "$(CURDIR)/pyproject.toml":/src/pyproject.toml:ro \
	-v mela-company-desk-cargo:/usr/local/cargo/registry \
	-v mela-company-desk-target:/target \
	mela-company-desk-linux

help:  ## lists these
	@sed -n 's/^\([a-z-]*\):.*## /  \1\t/p' $(MAKEFILE_LIST) | expand -t 20

up:  ## builds and starts the server
	docker compose up -d --build

test:  ## runs the tests of the server
	docker compose exec app pytest -q

desktop-dev:  ## runs the desktop app on this computer; needs Rust
	cd desktop/src-tauri && cargo run

desktop-test:  ## tests the desktop app, in Docker
	$(LINUX_IMAGE)
	$(LINUX) sh -c 'cargo clippy --locked --all-targets -- -D warnings && cargo test --locked'

desktop-linux:  ## packages the desktop app for Linux (.deb), in Docker, into desktop/dist
	$(LINUX_IMAGE)
	$(LINUX) sh -c 'cargo tauri build --bundles deb -- --locked \
		&& mkdir -p ../dist && cp /target/release/bundle/deb/*.deb ../dist/'

# Without the flag, the app would hold the folder names of whoever built it.
desktop-app:  ## packages the desktop app for this computer; needs Rust and tauri-cli
	cd desktop/src-tauri && RUSTFLAGS="--remap-path-prefix=$(HOME)=/build" cargo tauri build -- --locked

# Runs forge from the pinned image (same solc, same bytes). `FORGE=forge make test` uses yours.
IMAGE = ghcr.io/foundry-rs/foundry:v1.8.3@sha256:2e4287278639262de76db72477301d5d3212fa1b1cce710d7d148750a46ce9e7
FORGE ?= docker run --rm --user $(shell id -u):$(shell id -g) -e HOME=/work -v $(CURDIR):/work -w /work --entrypoint forge $(IMAGE)

.PHONY: test build

test:
	$(FORGE) test -vv $(ARGS)

build:
	$(FORGE) build

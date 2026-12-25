# SPDX-License-Identifier: Apache-2.0
# The nautra image: the binary a release built and tested, and nothing else
# that runs. It is built from that binary, not from source, so what is in the
# image is what the integration suite ran.
#
#   docker run --rm -v "$PWD:/w:ro" ghcr.io/nautrahq/nautra:X.Y.Z run /w/hello.wasm
#
# There is no `latest`: name the version you mean.
#
# A platform that runs a container per agent (Amazon Bedrock AgentCore
# Runtime wants linux/arm64, Cloudflare Containers linux/amd64) starts from
# this image and adds a composition file and the images it names.
#
# There is no shell in it and no package manager, so a Dockerfile that starts
# here adds files with COPY and has nothing to RUN. One that needs more (the
# native programs its tools and checks name) starts from its own base and
# takes the binary, which is linked statically and runs on any:
#
#   COPY --from=ghcr.io/nautrahq/nautra:X.Y.Z /usr/local/bin/nautra /usr/local/bin/nautra

# The user is made where there is a program to make one. Nothing of this
# stage is in the image but the three things copied out of it below.
FROM debian:trixie-slim AS user
RUN useradd --uid 10001 --no-create-home --home-dir /home/nautra --shell /usr/sbin/nologin nautra \
 && install -d -o nautra -g nautra /home/nautra

# Certificates for outbound HTTPS and for pulling from a registry, and the
# few files a program expects of a system (/tmp, time zones). No library: the
# binary is linked statically. Distroless publishes no versions: the tag is
# whatever is current when a release is built.
FROM gcr.io/distroless/static-debian13

# Not root: nothing nautra does needs it, and the sandbox for native commands
# refuses to run as root.
COPY --from=user /etc/passwd /etc/group /etc/
COPY --from=user --chown=nautra:nautra /home/nautra /home/nautra

ARG TARGETARCH
COPY dist/image/${TARGETARCH}/nautra /usr/local/bin/nautra
COPY LICENSE NOTICE /usr/share/doc/nautra/

USER nautra
WORKDIR /home/nautra
ENTRYPOINT ["nautra"]
CMD ["help"]

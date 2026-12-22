---
title: Contributors run Quasarr on their own machine and only the browser runtime in Docker
author: Quasarr
date: 2026-12-22
touches:
  - docker/dev_runtime.py
  - docker/supervisor.py
  - CONTRIBUTING.md
---

## Decided
A development start runs the checkout directly on the machine and the released browser runtime in a container. The two private sockets between them are carried over the container's standard input and output.

Why: The owner wants contributors to use the browser and their own GitHub sign-in as in production, without building an image, without an open port in the runtime and without showing how the runtime works. Requests take the same path as in production. The runtime decides on sponsor and contributor access itself, so a changed checkout only changes what its own pages claim.

The runtime version comes from the production Dockerfile and the transport module from the image, so neither can drift.

## Tried and ruled out
- Mounting the checkout into the combined beta image. A beta image cannot be taken for granted, and Quasarr then runs inside Docker, where the owner does not want it for development.
- Installing the checkout into the runtime image at container start. It worked, but it has the same drawback.
- Sharing the sockets through a mounted folder. Docker on macOS runs in a virtual machine, and Unix sockets do not cross into it.

## Watch out
- Never publish a port for the runtime to make development easier.
- The container's standard output belongs to the tunnel. Anything printed there breaks it, so logs go to standard error.
- Python on Windows has no Unix sockets. Contributors there use WSL.

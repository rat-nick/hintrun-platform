# The image of the `c` and `cpp` language profiles (config.toml, FR-83, D55): C and
# C++ programs written in Code::Blocks (MinGW) on the school's Windows PCs, built with
# this Debian's gcc and g++. One image serves both profiles; `make sandbox-image`
# builds it once, from the Dockerfile of the first profile that names it (this one).
#
# Python is here only for the runner (D55), the same version as the python image.
ARG PYTHON_VERSION=3.12.15
FROM python:${PYTHON_VERSION}-slim

# gcc and g++ from the base image's Debian (13, gcc 14), with the C and C++ standard
# libraries' headers. No recommended packages: nothing the build does not need is in
# the sandbox.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends gcc g++ libc6-dev \
    && rm -rf /var/lib/apt/lists/*

# The build command of both profiles. The memory baselines (an idle program of each
# language) are built with it, so they link exactly like a student's program.
COPY sandbox/gcc-build.sh /opt/gcc/build
COPY sandbox/gcc-baseline.c /opt/gcc/baseline.c
COPY sandbox/gcc-baseline.cpp /opt/gcc/baseline.cpp
RUN chmod 0755 /opt/gcc/build \
    && chmod 0644 /opt/gcc/baseline.c /opt/gcc/baseline.cpp \
    && /opt/gcc/build c /opt/gcc/baseline.c /opt/gcc/baseline-c \
    && /opt/gcc/build c++ /opt/gcc/baseline.cpp /opt/gcc/baseline-cpp

# A fixed uid, as in every sandbox image: the --user flag of `docker run` names it.
RUN useradd --uid 10001 sandbox --no-create-home --shell /usr/sbin/nologin
WORKDIR /sandbox
USER sandbox
# Owned by root and the filesystem is mounted read-only at run time.
COPY src/hintrun/runner.py /sandbox/runner.py
ENTRYPOINT ["python3"]

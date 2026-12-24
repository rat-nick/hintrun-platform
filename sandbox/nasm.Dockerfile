# The image of the `nasm` language profile (config.toml, FR-55, D55): 32-bit x86 NASM
# programs written for SASM, built the way SASM builds them on Linux. Built by
# `make sandbox-image` from the repository root, because the runner lives in src/.
#
# Python is here only for the runner (D55), the same version as the python image.
ARG PYTHON_VERSION=3.12.15
FROM python:${PYTHON_VERSION}-slim

# nasm assembles, gcc with the 32-bit libraries (gcc-multilib) links, as in SASM. No
# recommended packages: nothing the build does not need is in the sandbox.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends nasm gcc gcc-multilib \
    && rm -rf /var/lib/apt/lists/*

# SASM's io.inc and the macro.c it links with every program, from a pinned release
# (SASM v3.16.0, github.com/Dman95/SASM). Fetched at build and checked against these
# sha256 sums, so a changed upstream file fails the build instead of changing what
# students' programs do. SASM is GPL-3.0; its licence goes along with the files (io.inc
# and macro.c carry no header of their own, and are used unchanged).
ARG SASM_COMMIT=c622d5a0f00e1391171b372dac42af0f54dc2538
ADD --checksum=sha256:df58970614be8107e2677364965a5f0d33677f135acba210436c4682ca4ae059 \
    https://raw.githubusercontent.com/Dman95/SASM/${SASM_COMMIT}/Linux/share/sasm/include/io.inc \
    /opt/sasm/include/io.inc
ADD --checksum=sha256:6c5dd10364c1242498b484afe186547b0974f37f983cddb4caee2cefbbbf703b \
    https://raw.githubusercontent.com/Dman95/SASM/${SASM_COMMIT}/Linux/share/sasm/NASM/macro.c \
    /opt/sasm/macro.c
ADD --checksum=sha256:8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903 \
    https://raw.githubusercontent.com/Dman95/SASM/${SASM_COMMIT}/COPYING \
    /opt/sasm/COPYING

# SASM compiles macro.c before every build (`gcc -x c macro.c -c -g -o macro.o -m32`);
# the same command once here gives the same object and saves the time per submission.
# ADD leaves the files 0600; the sandbox user must be able to read them.
RUN chmod 0644 /opt/sasm/include/io.inc /opt/sasm/macro.c /opt/sasm/COPYING \
    && gcc -x c /opt/sasm/macro.c -c -g -o /opt/sasm/macro.o -m32 \
    && chmod 0644 /opt/sasm/macro.o

# The build command of the profile: assemble, then link, as SASM does. The memory
# baseline (an idle io.inc program) is built with it, so it links exactly like a
# student's program.
COPY sandbox/sasm-build.sh /opt/sasm/build
COPY sandbox/nasm-baseline.asm /opt/sasm/baseline.asm
RUN chmod 0755 /opt/sasm/build \
    && /opt/sasm/build /opt/sasm/baseline.asm /opt/sasm/baseline

# A fixed uid, as in every sandbox image: the --user flag of `docker run` names it.
RUN useradd --uid 10001 sandbox --no-create-home --shell /usr/sbin/nologin
WORKDIR /sandbox
USER sandbox
# Owned by root and the filesystem is mounted read-only at run time.
COPY src/hintrun/runner.py /sandbox/runner.py
ENTRYPOINT ["python3"]

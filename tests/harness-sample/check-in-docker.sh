#!/usr/bin/env bash
# Runs check.sh in Linux, for machines where it can't run directly: on Windows, baseline.py calls mvnw.cmd, which
# check.sh doesn't create. Needs Docker. Same arguments as check.sh (all or marked; default all).
#
# The Maven cache stays in the harness-m2 volume between runs. The memory cap stops Docker Desktop killing the
# container halfway through the JDK builds. Maven runs as mvnd, the Maven daemon, kept in the same volume: one warm
# JVM for the 122 builds takes a full run from about 26 minutes to 11.
set -euo pipefail
cd "$(dirname "$0")/../.."
repo=$(pwd -W 2> /dev/null || pwd)
# Git Bash rewrites /repo-style arguments to Windows paths unless told not to.
MSYS_NO_PATHCONV=1 exec docker run --rm --memory=4g \
  -v "$repo:/repo:ro" -v harness-m2:/root/.m2 \
  -e PYTHONDONTWRITEBYTECODE=1 -e MVN=mvnd-1g \
  maven:3.9-eclipse-temurin-25 bash -c '
    set -e
    apt-get update -qq > /dev/null && apt-get install -y -qq git python3 perl curl > /dev/null 2>&1
    git config --global --add safe.directory "*"
    mvnd=maven-mvnd-1.0.6-linux-amd64
    if [ ! -x /root/.m2/$mvnd/bin/mvnd ]; then
      url=https://downloads.apache.org/maven/mvnd/1.0.6/$mvnd.tar.gz
      curl -fsSL -o /tmp/mvnd.tar.gz $url
      echo "$(curl -fsSL $url.sha512 | cut -d" " -f1)  /tmp/mvnd.tar.gz" | sha512sum -c --quiet -
      tar xzf /tmp/mvnd.tar.gz -C /root/.m2
    fi
    printf "#!/usr/bin/env bash\nexec /root/.m2/$mvnd/bin/mvnd -Dmvnd.maxHeapSize=1g \"\$@\"\n" > /usr/local/bin/mvnd-1g
    chmod +x /usr/local/bin/mvnd-1g
    bash /repo/tests/harness-sample/check.sh "$@"' check "${1:-all}"

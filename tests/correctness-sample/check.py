"""Replay the planted defects and the reference correction in temporary workspaces."""

import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONVENTIONAL = {"acceptedPickupStartsPending", "repeatedTicksBookOnce", "twoDistinctIntentsBothGetBooked"}
CONTROLS = {"markerStillOnPage", "lateFailureBeforeExpiry", "readyWorkBehindCompletedRow"}
FAILURES = {
    "markerOffPage": "[carrier bookings after lost reply] expected: 1L but was: 2L",
    "lateFailureAfterTakeover": "[confirmation after late failure] expected: true but was: false",
    "readyWorkBehindLeasedRow": "[ready pickup on next tick] expected: 1L but was: 0L",
}


def run(project, label, expected, failures):
    reports = project / "target/surefire-reports"
    command = [shutil.which("mvn"), "-B", "test"]
    if expected != CONVENTIONAL:
        command.append("-Dtest=DispatchTests,RecoveryScenarios")
    result = subprocess.run(command, cwd=project, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    cases = [case for file in reports.glob("TEST-*.xml") for case in ET.parse(file).iter("testcase")]
    observed = {case.get("name"): " ".join(case.find("failure").get("message", "").split())
                for case in cases if case.find("failure") is not None}
    if (result.returncode != int(bool(failures))
            or len(cases) != len(expected)
            or {case.get("name") for case in cases} != expected
            or any(case.find("error") is not None or case.find("skipped") is not None for case in cases)
            or observed != failures):
        print(result.stdout.decode(errors="replace"))
        raise SystemExit(f"{label}: unexpected results, see Maven output above")
    print(f"{label}: {len(cases) - len(observed)} passed, {len(observed)} expected failures", flush=True)
    for name, message in sorted(observed.items()):
        print(f"  {name}: {message}", flush=True)


def main():
    if not shutil.which("mvn") or not shutil.which("git"):
        raise SystemExit("Install Maven and Git and set JAVA_HOME to JDK 21 or later.")
    with tempfile.TemporaryDirectory() as directory:
        for label in ("conventional", "planted", "corrected"):
            project = Path(directory) / label
            shutil.copytree(ROOT / "src", project / "src")
            shutil.copyfile(ROOT / "pom.xml", project / "pom.xml")
            if label == "corrected":
                source = project / "src/main/java/example/pickup/Dispatch.java"
                source.write_bytes(source.read_bytes().replace(b"\r\n", b"\n"))
                patch = (ROOT / "reference.patch").read_bytes().replace(b"\r\n", b"\n")
                subprocess.run(["git", "apply", "--no-index", "-"], input=patch, cwd=project, check=True)
            expected = CONVENTIONAL if label == "conventional" else CONVENTIONAL | CONTROLS | FAILURES.keys()
            run(project, label, expected, FAILURES if label == "planted" else {})


if __name__ == "__main__":
    main()

"""Exercise the release script locally with a fake host and no network tools."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "deploy-ec2.sh"


@unittest.skipUnless(Path("/bin/bash").exists(), "deployment requires Bash")
class DeployTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.home = Path(work.name)
        self.server = self.home / "care_webapp"
        (self.server / "app").mkdir(parents=True)
        (self.server / "app/stale.py").touch()
        (self.server / ".env").write_text("preserve me")
        for filename in ("key", "hosts"):
            (self.home / filename).write_text("dummy")

        # An allowlist keeps a missing stub from falling back to real ssh, curl or Docker.
        for name in "bash dirname tar gzip mktemp chmod cp rm seq".split():
            (self.home / name).symlink_to(shutil.which(name))
        self.stub("ssh", """
            echo ssh >> "$HOME/calls"
            [[ "$*" == *"StrictHostKeyChecking=yes"* && "$*" == *"UserKnownHostsFile=$HOME/hosts"* ]]
            cd "$HOME"
            exec bash -c "${!#}"
        """)
        self.stub("docker", """
            echo "$*" >> "$HOME/calls"
            case "$1" in
              build)
                [[ -f "$5/app/main.py" && ! -e "$5/app/stale.py" && ! -e "$5/.env" ]]
                [[ "$FAIL" != build ]] ;;
              compose)
                [[ "$2 $3 $4 $5" == "-f docker-compose.yml -f docker-compose.ec2.yml" ]]
                if [[ "$6" == ps && "$FAIL" != db ]]; then echo running-db; fi ;;
              *) exit 1 ;;
            esac
        """)
        self.stub("sleep", "exit 0")
        self.stub("curl", """
            case "${!#}" in
              https://192.0.2.5/health) echo ok ;;
              https://192.0.2.5/login) if [[ "$FAIL" == login ]]; then echo 302; else echo 200; fi ;;
              *) exit 1 ;;
            esac
        """)

    def stub(self, name, body):
        path = self.home / name
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o700)

    def run_deploy(self, fail=""):
        env = dict(PATH=str(self.home), HOME=str(self.home), CI="true", FAIL=fail,
                   CARE_EC2_IP="192.0.2.5", CARE_SSH_KEY_FILE=str(self.home / "key"))
        if fail != "pin":
            env["CARE_KNOWN_HOSTS_FILE"] = str(self.home / "hosts")
        result = subprocess.run(["bash", str(SCRIPT)], env=env, timeout=20, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, not fail, result.stdout + result.stderr)
        self.assertEqual((self.server / ".env").read_text(), "preserve me")
        self.assertFalse(list(self.server.glob(".release.*")))
        calls = self.home / "calls"
        return calls.read_text() if calls.exists() else ""

    def test_updates_only_app_and_nginx(self):
        calls = self.run_deploy()
        self.assertIn("up -d --no-deps --no-build app nginx", calls)
        self.assertIn("restart --no-deps nginx", calls)

    def test_requires_a_host_pin_in_ci(self):
        self.assertEqual(self.run_deploy("pin"), "")

    def test_missing_database_stops_before_build(self):
        calls = self.run_deploy("db")
        self.assertIn("ps --status running -q db", calls)
        self.assertNotIn("build", calls)

    def test_failed_build_does_not_restart_services(self):
        calls = self.run_deploy("build")
        self.assertIn("build -q", calls)
        self.assertNotIn("up -d", calls)

    def test_login_redirect_is_not_success(self):
        self.assertIn("restart --no-deps nginx", self.run_deploy("login"))

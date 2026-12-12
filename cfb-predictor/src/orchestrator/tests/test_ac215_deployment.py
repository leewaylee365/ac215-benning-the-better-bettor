"""Exercise the ac215 release script with local stand-ins for cloud commands."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "deploy_ac215_existing.sh"
SHA = "a" * 40
FAKE_COMMAND = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

name = Path(sys.argv[0]).name
args = sys.argv[1:]
state_file = Path(os.environ["MOCK_STATE"])
state = json.loads(state_file.read_text())
state["calls"].append([name, *args])
output = ""
status = 0
if name == "git":
    if "rev-parse" in args:
        output = "a" * 40
elif name == "docker":
    if args[:2] == ["image", "inspect"]:
        output = args[-1].split(":")[0] + "@sha256:" + "b" * 64
elif name == "curl":
    if os.environ.get("FAIL_HEALTH") == "true" or (
        os.environ.get("FAIL_CHAT") == "true" and args[-1].endswith("/ready/askdilzafer")
    ):
        status = 22
    elif args[-1].endswith("/askmike"):
        output = "403" if os.environ.get("BAD_CHAT_AUTH") == "true" else "401"
    elif "/injuries?" in args[-1]:
        output = json.dumps({"items": [], "has_more": False})
    else:
        output = json.dumps({"status": "ready"})
elif name == "gcloud":
    if args[:3] == ["run", "services", "describe"]:
        service = args[3]
        data = state["services"].setdefault(service, {"revision": service + "-old"})
        traffic = [{"revisionName": data["revision"], "percent": 100}]
        if "tag" in data:
            traffic.append({"tag": data["tag"], "revisionName": service + "-new",
                            "url": "https://stage.example"})
        container = {}
        if service == "market-intel-playerintel":
            container = {"command": ["uvicorn"], "args": ["market_intelligence.services.playerintel.main:app"]}
        if service == "bettor-orchestrator":
            container = {"env": [
                {"name": "PLAYERINTEL_API_URL", "value": "https://service.example"},
                {"name": "SUBSCRIBER_SERVICE_AUTH", "value": "true"},
            ]}
            if os.environ.get("MISSING_PLAYER_URL") == "true":
                container["env"] = []
        output = json.dumps({"status": {"url": "https://service.example", "traffic": traffic},
                             "spec": {"template": {"spec": {"containers": [container]}}}})
    elif args[:2] == ["run", "deploy"]:
        service = args[2]
        state["services"][service]["tag"] = next(a.split("=", 1)[1] for a in args if a.startswith("--tag="))
    elif args[:3] == ["run", "services", "update-traffic"]:
        service = args[3]
        for arg in args:
            if arg.startswith("--to-revisions="):
                state["services"][service]["revision"] = arg.split("=", 1)[1].split("=")[0]
            if arg.startswith("--remove-tags="):
                state["services"][service].pop("tag", None)
    elif args[:2] == ["auth", "print-identity-token"]:
        output = "test-token"
state_file.write_text(json.dumps(state))
if output:
    print(output)
sys.exit(status)
'''


class Ac215DeploymentTests(unittest.TestCase):
    def run_release(self, **overrides):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / "state.json"
            state.write_text(json.dumps({"calls": [], "services": {}}))
            for name in ("git", "gcloud", "docker", "curl"):
                command = root / name
                command.write_text(FAKE_COMMAND)
                command.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "MOCK_STATE": str(state),
                "PROJECT_ID": "ac215-l3d-labs",
                "REGION": "us-east1",
                "AR_REPO": "market-intel",
                "RELEASE_ID": "123-1",
                "RELEASE_SHA": SHA,
                **overrides,
            }
            result = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)
            return result, json.loads(state.read_text())

    def test_stages_every_service_before_promoting_in_dependency_order(self):
        result, state = self.run_release()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = state["calls"]
        deploys = [c for c in calls if c[:3] == ["gcloud", "run", "deploy"]]
        promotions = [c for c in calls if c[:4] == ["gcloud", "run", "services", "update-traffic"]
                      and any(a.startswith("--to-revisions=") for a in c)]
        expected = ["market-intel", "market-intel-playerintel", "bettor-etl", "bettor-regression",
                    "bettor-orchestrator", "bettor-web"]
        self.assertEqual([c[3] for c in deploys], expected)
        self.assertEqual([c[4] for c in promotions], expected)
        self.assertLess(calls.index(deploys[-1]), calls.index(promotions[0]))
        for call in deploys:
            self.assertIn("--no-traffic", call)
            self.assertTrue(any("@sha256:" in arg for arg in call))
            self.assertFalse(any(arg.startswith("--set-env-vars") or arg.startswith("--service-account")
                                 for arg in call))
        self.assertEqual(next(a for a in deploys[0] if a.startswith("--image=")),
                         next(a for a in deploys[1] if a.startswith("--image=")))
        self.assertTrue(any(c[0] == "curl" and c[-1].endswith("/ready/askdilzafer") for c in calls))

    def test_health_failure_does_not_promote(self):
        result, state = self.run_release(FAIL_HEALTH="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(any(a.startswith("--to-revisions=") for a in call) for call in state["calls"]))

    def test_refuses_wrong_project_before_cloud_operations(self):
        result, state = self.run_release(PROJECT_ID="bettor-project")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(state["calls"], [])

    def test_chat_readiness_failure_does_not_promote(self):
        result, state = self.run_release(FAIL_CHAT="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(any(a.startswith("--to-revisions=") for a in call) for call in state["calls"]))

    def test_missing_player_url_stops_before_build(self):
        result, state = self.run_release(MISSING_PLAYER_URL="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PLAYERINTEL_API_URL", result.stderr)
        self.assertFalse(any(c[0] == "docker" for c in state["calls"]))

    def test_chat_auth_failure_does_not_promote(self):
        result, state = self.run_release(BAD_CHAT_AUTH="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(any(a.startswith("--to-revisions=") for a in call) for call in state["calls"]))


class DeploymentScopeTests(unittest.TestCase):
    def select(self, event, target="", changed="", ref="refs/heads/main", before="b" * 40):
        workflow = (SCRIPT.parents[2] / ".github" / "workflows" / "cfb-predictor-deploy.yml").read_text()
        step = workflow.split("      - id: select\n", 1)[1].split("\n  tests:", 1)[0]
        command = textwrap.dedent(step.split("        run: |\n", 1)[1])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fake_git = root / "git"
            fake_git.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys\n"
                "if sys.argv[1] == 'diff':\n"
                "    sys.stdout.buffer.write(os.environ['CHANGED'].encode() + b'\\0')\n"
            )
            fake_git.chmod(0o755)
            output = root / "output"
            env = {
                **os.environ,
                "PATH": f"{root}:{os.environ['PATH']}",
                "EVENT_NAME": event,
                "TARGET": target,
                "BEFORE": before,
                "AFTER": SHA,
                "REF": ref,
                "CHANGED": changed,
                "RUNNER_TEMP": temp,
                "GITHUB_OUTPUT": str(output),
            }
            result = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)
            return result, output.read_text() if output.exists() else ""

    def test_cfb_changes_select_both_projects(self):
        result, output = self.select("push", changed="cfb-predictor/frontend/src/App.tsx")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, "bettor=true\nac215=true\n")

    def test_mi_changes_select_only_ac215(self):
        result, output = self.select("push", changed="market-intelligence/src/market_intelligence/api.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, "bettor=false\nac215=true\n")

    def test_manual_bettor_does_not_select_ac215(self):
        result, output = self.select("workflow_dispatch", target="cloud-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(output, "bettor=true\nac215=false\n")

    def test_ac215_rejects_non_main_and_unknown_push_base(self):
        result, _ = self.select("workflow_dispatch", target="ac215", ref="refs/heads/feature")
        self.assertNotEqual(result.returncode, 0)
        result, _ = self.select("push", changed="market-intelligence/README.md", before="0" * 40)
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


SCRIPT = Path(__file__).resolve().parents[3] / "scripts/deploy_cloud_run.sh"


def run_deploy(subscriber_url="", subscriber_auth="", **overrides):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        log = root / "commands"
        for command in ("docker", "gcloud", "curl"):
            executable = root / command
            executable.write_text(
                "#!/bin/bash\n"
                "printf '%s\\n' \"${0##*/} $*\" >> \"$COMMAND_LOG\"\n"
                "if [[ ${0##*/} == gcloud && $1 == run && $2 == services && $3 == describe ]]; then\n"
                "  printf 'https://%s.example\\n' \"$4\"\n"
                "fi\n"
            )
            executable.chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{root}:{os.environ['PATH']}",
            "COMMAND_LOG": str(log),
            "PROJECT_ID": "test-project",
            "REGION": "us-east1",
            "TAG": "test",
            "SUBSCRIBER_API_URL": subscriber_url,
            "PLAYERINTEL_API_URL": "",
            "SUBSCRIBER_SERVICE_AUTH": subscriber_auth,
            **overrides,
        }
        result = subprocess.run(
            ["bash", str(SCRIPT), "bettor-orchestrator"], env=env,
            capture_output=True, text=True, check=False,
        )
        return result, log.read_text() if log.exists() else ""


def test_subscriber_env_is_added_without_replacing_other_envs():
    result, commands = run_deploy("https://market-intel.example", "true")
    assert result.returncode == 0, result.stderr
    deploy = next(line for line in commands.splitlines() if line.startswith("gcloud run deploy bettor-orchestrator "))
    assert "--update-env-vars=^|^" in deploy
    assert "|SUBSCRIBER_API_URL=https://market-intel.example|SUBSCRIBER_SERVICE_AUTH=true" in deploy
    assert "--set-env-vars" not in deploy


def test_omitting_subscriber_config_preserves_existing_values():
    result, commands = run_deploy()
    assert result.returncode == 0, result.stderr
    deploy = next(line for line in commands.splitlines() if line.startswith("gcloud run deploy bettor-orchestrator "))
    assert "--update-env-vars=^|^" in deploy
    assert "SUBSCRIBER_API_URL" not in deploy


def test_private_subscriber_service_requires_service_auth_before_build():
    result, commands = run_deploy("https://market-intel.example")
    assert result.returncode != 0
    assert "SUBSCRIBER_SERVICE_AUTH=true" in result.stderr
    assert not commands


def test_playerintel_env_is_deployed_with_service_auth_once():
    result, commands = run_deploy(
        "https://market-intel.example", "true", PLAYERINTEL_API_URL="https://playerintel.example",
    )
    assert result.returncode == 0, result.stderr
    deploy = next(line for line in commands.splitlines() if line.startswith("gcloud run deploy bettor-orchestrator "))
    assert "|PLAYERINTEL_API_URL=https://playerintel.example" in deploy
    assert deploy.count("|SUBSCRIBER_SERVICE_AUTH=true") == 1


def test_private_playerintel_requires_service_auth_before_build():
    result, commands = run_deploy(PLAYERINTEL_API_URL="https://playerintel.example")
    assert result.returncode != 0
    assert "SUBSCRIBER_SERVICE_AUTH=true" in result.stderr
    assert not commands


def test_cloud_legacy_deploy_uses_selected_identity_secrets_and_no_calibration():
    runtime = "shared-runtime@test-project.iam.gserviceaccount.com"
    result, commands = run_deploy(
        BUILD_METHOD="cloud", RUNTIME_SA=runtime, CFBD_SECRET="CFBD_API_KEY",
        ANTHROPIC_SECRET="ANTHROPIC_API_KEY", LEGACY_PAPER_MODE="true",
    )
    assert result.returncode == 0, result.stderr
    assert "gcloud builds submit src/orchestrator " in commands
    assert not any(line.startswith("docker ") for line in commands.splitlines())
    deploy = next(line for line in commands.splitlines() if line.startswith("gcloud run deploy bettor-orchestrator "))
    assert f"--service-account={runtime}" in deploy
    assert "ANTHROPIC_API_KEY=ANTHROPIC_API_KEY:latest" in deploy
    assert "|CALIBRATION_PATH=|" in deploy
    assert "|LEGACY_PAPER_MODE=true" in deploy
    assert commands.count(f"--member=serviceAccount:{runtime} --role=roles/run.invoker") == 2


def test_invalid_build_method_fails_before_cloud_commands():
    result, commands = run_deploy(BUILD_METHOD="invalid")
    assert result.returncode != 0
    assert "BUILD_METHOD must be docker or cloud" in result.stderr
    assert not commands

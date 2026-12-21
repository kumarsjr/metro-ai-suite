# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0
"""Tests for setup script defaults without deploying services."""

import json
import os
import subprocess
from pathlib import Path

import pytest

SETUP_SCRIPT = Path(__file__).resolve().parents[2] / "setup.sh"


def run_setup(command, env=None, args=(), expected_returncode=0):
    test_env = {"PATH": os.defpath, "VLM_MODEL_NAME": "test/model", **(env or {})}
    result = subprocess.run(
        [
            "bash",
            "--noprofile",
            "--norc",
            "-c",
            'source "$1" --setenv >/dev/null && ' + command,
            "bash",
            str(SETUP_SCRIPT),
            *map(str, args),
        ],
        env={key: value for key, value in test_env.items() if value is not None},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == expected_returncode, result.stderr
    return result


@pytest.mark.parametrize(
    "model",
    [
        "OpenVINO/Phi-3.5-vision-instruct-int8-ov",
        "OpenVINO/Qwen2-VL-2B-Instruct-int4-ov",
    ],
)
def test_setup_exports_selected_model(model):
    result = run_setup("printenv VLM_MODEL_NAME", {"VLM_MODEL_NAME": model})
    assert result.stdout.strip() == model


@pytest.mark.parametrize("model", [None, ""])
def test_setup_requires_explicit_model_selection(model):
    result = run_setup(
        "printenv VLM_MODEL_NAME",
        {"VLM_MODEL_NAME": model},
        expected_returncode=1,
    )
    assert "VLM_MODEL_NAME is required" in result.stderr


@pytest.mark.parametrize(
    ("vendors", "render_device", "expected"),
    [
        ([], True, "CPU"),
        (["0x8086"], True, "GPU"),
        (["0x1002"], True, "CPU"),
        (["0x1002", "0x8086"], True, "GPU"),
        (["0x8086"], False, "CPU"),
    ],
)
def test_detect_vlm_target_device(tmp_path, vendors, render_device, expected):
    dri = tmp_path / "dri"
    drm = tmp_path / "drm"
    dri.mkdir()
    drm.mkdir()
    for index, vendor in enumerate(vendors, start=128):
        name = f"renderD{index}"
        device = drm / name / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
        if render_device:
            (dri / name).symlink_to("/dev/null")

    result = run_setup(
        'detect_vlm_target_device "$2" "$3"',
        {"VLM_TARGET_DEVICE": "CPU"},
        (dri, drm),
    )
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(
    ("device", "si_device", "image_tag", "expected_si"),
    [
        ("CPU", "GPU", "2026.4.0", "GPU"),
        ("GPU", "GPU", "2026.4.0-gpu", "CPU"),
        ("GPU", "NPU", "2026.4.0-gpu", "CPU"),
    ],
)
def test_device_override_configures_ovms_and_si(
    device, si_device, image_tag, expected_si
):
    result = run_setup(
        "printenv VLM_TARGET_DEVICE OVMS_TAG TC_SI_TARGET_DEVICE",
        {"VLM_TARGET_DEVICE": device, "TC_SI_TARGET_DEVICE": si_device},
    )
    assert result.stdout.splitlines() == [device, image_tag, expected_si]


@pytest.mark.parametrize("device", [None, ""])
def test_setup_automatically_selects_host_device(device):
    env = {}
    if device is not None:
        env["VLM_TARGET_DEVICE"] = device
    result = run_setup(
        "printenv VLM_TARGET_DEVICE OVMS_TAG; detect_vlm_target_device /dev/dri /sys/class/drm",
        env,
    )
    selected, image_tag, detected = result.stdout.splitlines()
    assert selected == detected
    assert image_tag == ("2026.4.0-gpu" if detected == "GPU" else "2026.4.0")


@pytest.mark.parametrize(
    ("fetch_status", "download_status", "with_log"),
    [(22, 0, False), (0, 23, True), (0, 23, False), (0, 0, False)],
)
def test_model_preparation_diagnostics(
    tmp_path, fetch_status, download_status, with_log
):
    helper = tmp_path / "helper.sh"
    helper.write_text(
        "#!/bin/bash\n"
        "# SPDX-FileCopyrightText: (C) 2026 Intel Corporation\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        "set -euo pipefail\n"
        "echo 'Downloader progress'\n"
        "echo 'Downloader stderr' >&2\n"
        f"exit {download_status}\n"
    )
    models = tmp_path / ".ovms/models"
    generated = models / "openvino_models/cpu/int8/config_all.json"
    generated.parent.mkdir(parents=True)
    generated.write_text(
        json.dumps(
            {
                "model_config_list": [
                    {"config": {"name": "test/model", "base_path": "test/model"}}
                ]
            }
        )
    )
    if with_log:
        log_dir = tmp_path / ".model_download_logs"
        log_dir.mkdir()
        (log_dir / "model_download_test.log").write_text("Download failure details\n")

    failed = bool(fetch_status or download_status)
    command = (
        'cd "$2" && export OVMS_CONFIG_DIR="$PWD/.ovms"; '
        + (
            f"curl() {{ return {fetch_status}; }}; "
            if fetch_status
            else 'curl() { cp "$PWD/helper.sh" "$4"; }; '
        )
        + 'prepare_ovms_model && printf "MODEL=<%s>\\n" "$VLM_STORAGE_MODEL_NAME"'
    )
    result = run_setup(
        command,
        env={"VLM_TARGET_DEVICE": "CPU"},
        args=(tmp_path,),
        expected_returncode=1 if failed else 0,
    )
    assert "Checking for model:" in result.stderr
    assert "Fetching get_model.sh" in result.stderr
    if fetch_status:
        assert "ERROR: Failed to download get_model.sh" in result.stderr
        assert "Downloader progress" not in result.stderr
    else:
        assert "Downloader progress" in result.stderr
        assert "Downloader stderr" in result.stderr
        assert "Downloader progress" not in result.stdout
        if download_status:
            assert "exit code: 23" in result.stderr
            if with_log:
                assert "Last 30 lines from log:" in result.stderr
                assert "Download failure details" in result.stderr
            else:
                assert "No model download log found in:" in result.stderr
        else:
            assert "Created config.json" in result.stderr
            assert "MODEL=<test/model>\n" in result.stdout
    if failed:
        assert "MODEL=<" not in result.stdout


def test_cached_model_keeps_diagnostics_out_of_model_name(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "config.json").write_text(
        json.dumps({"model_config_list": [{"config": {"name": "test/model"}}]})
    )
    result = run_setup(
        'export OVMS_CONFIG_DIR="$2"; '
        'prepare_ovms_model && printf "MODEL=<%s>\\n" "$VLM_STORAGE_MODEL_NAME"',
        env={"VLM_TARGET_DEVICE": "CPU"},
        args=(tmp_path,),
    )
    assert "Skipping export." in result.stderr
    assert "MODEL=<test/model>\n" in result.stdout


AGENT_DIR = SETUP_SCRIPT.parent
RI_DIR = AGENT_DIR.parent
RECIPE_DIR = RI_DIR.parent
INTERSECTION_NAME = json.loads(
    (AGENT_DIR / "src/config/deployment_instance.json").read_text()
)["name"]
USE_RECIPE = 'DEPS_DIR="$2"; RI_DIR="$2/smart-intersection"; '


def run_script(option, env):
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", 'source "$1" "$2"', "bash",
         str(SETUP_SCRIPT), option],
        env={"PATH": os.defpath, **env},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )


@pytest.fixture
def fake_docker(tmp_path):
    """Environment with a docker CLI that records its calls instead of running them."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/bash\n"
        "# SPDX-FileCopyrightText: (C) 2026 Intel Corporation\n"
        "# SPDX-License-Identifier: Apache-2.0\n"
        'printf "%s\\n" "$*" >> "$DOCKER_LOG"\n'
        'if [ "$1" = ps ]; then printf "%s" "${FAKE_RUNNING_CONTAINER:-}"; fi\n'
    )
    docker.chmod(0o755)
    env = {"PATH": f"{bin_dir}{os.pathsep}{os.defpath}", "DOCKER_LOG": str(log)}
    return env, lambda: log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def recipe(tmp_path):
    """Minimal stand-in for the Vision recipe folder with Smart Intersection in it."""
    root = tmp_path / "recipe"
    secrets = root / "smart-intersection/src/secrets"
    secrets.mkdir(parents=True)
    (secrets / "supass").write_text("secret")
    (root / "compose-scenescape.yml").write_text("services: {}\n")

    def write_install(path, body):
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)

    write_install(root / "smart-intersection/install.sh", "exit 0\n")
    write_install(
        root / "install.sh", 'echo "$1" > installed.txt && touch docker-compose.yml\n'
    )
    return root, write_install


def test_setup_uses_enclosing_smart_intersection_folder():
    result = run_setup("printenv RI_DIR DEPS_DIR")
    assert result.stdout.splitlines() == [str(RI_DIR), str(RECIPE_DIR)]


@pytest.mark.parametrize(
    ("env", "project"),
    [
        ({}, INTERSECTION_NAME),
        ({"STIA_MODE": "attach"}, RECIPE_DIR.name),
        ({"STIA_MODE": "attach", "COMPOSE_PROJECT_NAME": "custom"}, "custom"),
    ],
)
def test_mode_selects_compose_project(env, project):
    result = run_setup('printf "%s\\n" "$PROJECT_NAME"', env)
    assert result.stdout.strip() == project


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"STIA_MODE": "shared"}, "Invalid STIA_MODE"),
        (
            {"STIA_MODE": "attach", "STIA_DEMO_INTERSECTION": "intersection_1"},
            "only available in isolated mode",
        ),
        (
            {"STIA_MODE": "attach", "ENABLE_TC": "true"},
            "only available in isolated mode",
        ),
    ],
)
def test_unsupported_mode_combinations_are_rejected(env, message):
    result = run_setup("true", env, expected_returncode=1)
    assert message in result.stderr


def test_isolated_compose_layers_agent_on_local_smart_intersection(fake_docker):
    env, docker_calls = fake_docker
    run_setup("stia_compose config", env)
    (call,) = docker_calls()
    assert call == (
        f"compose --project-directory {RECIPE_DIR}"
        f" -f {RECIPE_DIR}/compose-scenescape.yml"
        f" -f {AGENT_DIR}/docker/ri-override.yaml"
        f" -f {AGENT_DIR}/docker/agent-compose.yaml"
        f" -f {AGENT_DIR}/docker/metrics-manager-override.yaml"
        f" -p {INTERSECTION_NAME} config"
    )


def test_attach_compose_targets_recipe_deployment(fake_docker):
    env, docker_calls = fake_docker
    run_setup("stia_compose config", {**env, "STIA_MODE": "attach"})
    (call,) = docker_calls()
    assert call == (
        f"compose --project-directory {RECIPE_DIR}"
        f" -f {RECIPE_DIR}/docker-compose.yml"
        f" -f {AGENT_DIR}/docker/agent-compose.yaml config"
    )


@pytest.mark.parametrize(
    ("running", "expected"),
    [
        (
            "abc123",
            [
                "--no-build --no-deps --wait ovms-service",
                "--no-build --no-deps traffic-agent",
            ],
        ),
        ("", ["--no-build"]),
    ],
)
def test_attach_leaves_running_smart_intersection_untouched(
    fake_docker, running, expected
):
    env, docker_calls = fake_docker
    run_setup(
        "start_stack --no-build",
        {**env, "STIA_MODE": "attach", "FAKE_RUNNING_CONTAINER": running},
    )
    ups = [call.split(" up -d ")[1] for call in docker_calls() if " up -d " in call]
    assert ups == expected


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("isolated", f"-p {INTERSECTION_NAME} down"),
        ("attach", "rm -sf traffic-agent ovms-service"),
    ],
)
def test_stop_scope_follows_mode(fake_docker, mode, expected):
    env, docker_calls = fake_docker
    run_script("--stop", {**env, "STIA_MODE": mode})
    (call,) = docker_calls()
    assert call.endswith(expected)


def test_missing_smart_intersection_is_reported_without_cloning(tmp_path, fake_docker):
    env, _ = fake_docker
    missing = tmp_path / "recipe"
    result = run_setup(
        USE_RECIPE + "git() { echo GIT_CALLED; }; check_and_setup_dependencies",
        env,
        args=(missing,),
        expected_returncode=1,
    )
    assert "Smart Intersection was not found" in result.stdout
    assert "GIT_CALLED" not in result.stdout
    assert not missing.exists()


def test_dependency_install_failure_preserves_working_directory(recipe, fake_docker):
    env, _ = fake_docker
    root, write_install = recipe
    write_install(root / "smart-intersection/install.sh", "exit 23\n")
    result = run_setup(
        USE_RECIPE + 'before="$PWD"; '
        "check_and_setup_dependencies; status=$?; "
        '[ "$status" -eq 1 ] && [ "$PWD" = "$before" ]',
        env,
        args=(root,),
    )
    assert "Failed to run install.sh" in result.stdout


@pytest.mark.parametrize("installed", [False, True])
def test_attach_installs_smart_intersection_only_when_missing(recipe, installed):
    root, _ = recipe
    if installed:
        (root / "docker-compose.yml").write_text("services: {}\n")
    result = run_setup(
        USE_RECIPE + 'check_and_setup_dependencies && printf "SUPASS=%s\\n" "$SUPASS"',
        {"STIA_MODE": "attach"},
        args=(root,),
    )
    assert "SUPASS=secret" in result.stdout
    marker = root / "installed.txt"
    if installed:
        assert not marker.exists()
    else:
        assert marker.read_text() == "smart-intersection\n"


def test_attach_refuses_recipe_installed_for_another_application(recipe):
    root, _ = recipe
    (root / ".env").write_text("SAMPLE_APP=smart-parking\n")
    result = run_setup(
        USE_RECIPE + "check_and_setup_dependencies",
        {"STIA_MODE": "attach"},
        args=(root,),
        expected_returncode=1,
    )
    assert "set up for 'smart-parking'" in result.stdout
    assert not (root / "installed.txt").exists()

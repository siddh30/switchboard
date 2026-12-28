"""Run commands in a container that sees only the task folder."""

import asyncio
import os
import uuid

IMAGE = os.getenv("SWITCHBOARD_IMAGE", "switchboard-sandbox")
LINE_LIMIT = 32 * 1024 * 1024


def argv(name, command, work, state=None, read_only=False, network=True, env=None, ssh=None, attach=None,
         bridge=None, source=None):
    args = ["docker", "run", "--rm", "-i", "--name", name,
            "--user", f"{os.getuid()}:{os.getgid()}",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "1024",
            "--memory", "12g",
            # Host networking: the model server listens on localhost only.
            "--network", "host" if network else "none",
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-v", f"{work}:/work{':ro' if read_only else ''}"]
    if state:
        args += ["-v", f"{state}:/state", "-e", "HOME=/state"]
    else:
        args += ["-e", "HOME=/tmp"]
    if bridge:
        args += ["-v", f"{bridge}:/bridge:ro"]
    if source:
        args += ["-v", f"{source}:/source:ro"]
    if attach:
        args += ["-v", f"{attach}:/attach:ro"]
    if ssh:
        # A key made for agents, and a passwd entry so ssh can find the home folder.
        args += ["-v", f"{ssh}:/state/.ssh:ro", "-v", f"{ssh}/passwd:/etc/passwd:ro"]
    for key, value in (env or {}).items():
        args += ["-e", f"{key}={value}"]
    return args + [IMAGE] + command


async def kill(name):
    process = await asyncio.create_subprocess_exec(
        "docker", "kill", name, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL)
    await process.wait()


async def run(command, work, timeout=600, **options):
    """Run to completion and return (exit_code, output)."""
    name = f"sb-{uuid.uuid4().hex[:10]}"
    process = await asyncio.create_subprocess_exec(
        *argv(name, command, work, **options), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        await kill(name)
        raise
    return process.returncode, output.decode(errors="replace")

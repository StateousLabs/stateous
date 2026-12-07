# render-farm/machine.py
"""Run one machine of the farm: `python machine.py machine-a`.

A machine is a supervisor. This launcher gives it the name of the machine (its holder),
the label of its owner's team, and the header `x-machine-owner`, which names its owner.
Each machine works in its own copy of `../render-farm-supervisor`, below `./machines/`,
because a folder has one outbox and so one supervisor.
"""

import argparse
import asyncio
import os
import shutil
import signal
import sys
from pathlib import Path

from app import OWNERS, TEAMS

from stateous import supervise
from stateous.supervisor.remote import HttpTransport

SUPERVISOR = Path(__file__).parent.parent / "render-farm-supervisor"


def prepare(machine: str, url: str) -> Path:
    """The folder of `machine`: a copy of the supervisor's folder with its own
    `stateous.yaml`. A stop and a start again keep its outbox."""
    folder = Path.cwd() / "machines" / machine
    shutil.copytree(
        SUPERVISOR,
        folder,
        ignore=shutil.ignore_patterns("__pycache__", ".stateous"),
        dirs_exist_ok=True,
    )
    team = TEAMS[OWNERS[machine]]
    (folder / "stateous.yaml").write_text(
        f"url: {url}\ntasks: 1\nname: {machine}\nlabels:\n  team: {team}\n", encoding="utf-8"
    )
    return folder


async def run(machine: str, url: str) -> int:
    folder = prepare(machine, url)
    owner = OWNERS[machine]
    transport = HttpTransport(url, headers=lambda: {"x-machine-owner": owner})
    stop = asyncio.Event()

    def on_signal() -> None:
        if stop.is_set():
            os._exit(130)  # stop now: the render keeps the frames that its memory holds
        stop.set()  # the first signal: take no new task, and wait for the render

    # signal.signal, not loop.add_signal_handler: the second does not exist on Windows
    loop = asyncio.get_running_loop()
    numbers = [signal.SIGINT, signal.SIGTERM]
    if sys.platform == "win32":
        numbers.append(signal.SIGBREAK)  # Ctrl-Break
    for number in numbers:
        signal.signal(number, lambda _number, _frame: loop.call_soon_threadsafe(on_signal))
    return await supervise(folder, transport, stop=stop)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one machine of the render farm.")
    parser.add_argument("machine", choices=sorted(OWNERS), help="the name of the machine")
    parser.add_argument("--url", default="http://127.0.0.1:8080", help="the control plane")
    arguments = parser.parse_args()
    return asyncio.run(run(arguments.machine, arguments.url))


if __name__ == "__main__":
    sys.exit(main())

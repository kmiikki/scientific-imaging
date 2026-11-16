#!/usr/bin/env python3
"""Terminal umbrella launcher for the ROI tool suite.

Two operating modes are available:

Default
    Fast working-directory workflow. Only information that is actually needed
    to form the command is requested. Writing tools use -f by default, so
    existing outputs may be overwritten. The real command is always displayed
    before it is launched.

Assisted
    Guided mode for selecting common tool options. The individual ROI tools
    remain authoritative for final command-line validation.

Planned camera tools will use ``--`` to separate their own arguments from
arguments forwarded to roi-select.py.
"""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


TITLE = "ROI Tools"

MENU = [
    {
        "title": "ROI creation",
        "tools": [
            {
                "description": "Graphical ROI selection from image",
                "program": "roi-select.py",
            },
            {
                "description": "Threshold-assisted ROI selection",
                "program": "roi-aselect.py",
            },
            {
                "description": "Manual ROI definition",
                "program": "roi-manual.py",
            },
            {
                "description": "ROI from crop margins",
                "program": "roi-margins.py",
            },
            {
                "description": "Automatic content ROI / autocrop",
                "program": "roi-autocrop.py",
            },
        ],
    },
    {
        "title": "Camera ROI creation",
        "tools": [
            {
                "description": "OpenCV camera ROI selection",
                "program": "roi-camera.py",
                "roi_passthrough": True,
                "status": "planned",
            },
            {
                "description": "Raspberry Pi camera ROI selection",
                "program": "roi-rpicam.py",
                "roi_passthrough": True,
                "status": "planned",
            },
        ],
    },
    {
        "title": "ROI inspection and use",
        "tools": [
            {
                "description": "Show ROI information",
                "program": "roi-info.py",
            },
            {
                "description": "Crop image(s) using ROI",
                "program": "roi-crop.py",
            },
        ],
    },
    {
        "title": "Legacy / conversion",
        "tools": [
            {
                "description": "Convert roi.ini to roi.json",
                "program": "roi-ini2json.py",
            },
        ],
    },
]


class BackRequested(Exception):
    """Return from the current tool dialogue to the main menu."""


class PromptForm:
    """Small aligned terminal-prompt helper."""

    def __init__(self, labels: list[str]):
        self.width = max((len(label) for label in labels), default=0)

    def raw(self, label: str, hint: str = "") -> str:
        prompt = f"{label + ':':<{self.width + 1}}"
        if hint:
            prompt += f" {hint}"
        prompt += " "
        return input(prompt).strip()

    def required_text(self, label: str, hint: str = "[Enter = back]") -> str:
        value = self.raw(label, hint)
        if not value or is_back(value):
            raise BackRequested
        return strip_outer_quotes(value)

    def optional_text(
        self,
        label: str,
        *,
        hint: str,
        default: str | None = None,
    ) -> str | None:
        value = self.raw(label, hint)
        if is_back(value):
            raise BackRequested
        if not value:
            return default
        return strip_outer_quotes(value)

    def choice(
        self,
        label: str,
        choices: dict[str, tuple[str, ...]],
        *,
        default: str,
    ) -> str:
        names = "/".join(choices)
        while True:
            value = self.raw(label, f"[{names}] ({default})")
            if is_back(value):
                raise BackRequested
            if not value:
                return default

            lowered = value.lower()
            for canonical, aliases in choices.items():
                if lowered == canonical or lowered in aliases:
                    return canonical

            print(f"Invalid choice. Use: {', '.join(choices)}.")

    def yes_no(self, label: str, *, default: bool = False) -> bool:
        hint = "[Y/n]" if default else "[y/N]"
        while True:
            value = self.raw(label, hint)
            if is_back(value):
                raise BackRequested
            if not value:
                return default

            lowered = value.lower()
            if lowered in {"y", "yes"}:
                return True
            if lowered in {"n", "no"}:
                return False

            print("Enter y or n.")

    def arguments(self, label: str, hint: str = "[Enter = none]") -> list[str]:
        while True:
            value = self.raw(label, hint)
            if is_back(value):
                raise BackRequested
            if not value:
                return []
            try:
                return shlex.split(value)
            except ValueError as exc:
                print(f"Invalid argument string: {exc}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch ROI tools from a terminal workflow menu."
    )
    parser.add_argument(
        "-a",
        "--assisted",
        action="store_true",
        help="Start in assisted mode instead of the default WD-based mode.",
    )
    return parser.parse_args()


def is_back(value: str) -> bool:
    return value.lower() in {"b", "back"}


def strip_outer_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def flatten_menu() -> list[dict]:
    return [tool for category in MENU for tool in category["tools"]]


def print_menu(mode: str) -> list[dict]:
    tools = flatten_menu()
    number_width = max(2, len(str(len(tools))))
    description_width = max(len(tool["description"]) for tool in tools)
    program_width = max(len(tool["program"]) for tool in tools)

    print("")
    print(TITLE)
    print("=" * len(TITLE))
    print("")
    print(f"Mode:              {mode.capitalize()}")
    print(f"Working directory: {Path.cwd()}")
    if mode == "default":
        print("Overwrite:         enabled by default for writing tools (-f)")
    else:
        print("Overwrite:         selected per tool")

    number = 1
    for category in MENU:
        print("")
        print(category["title"])
        for tool in category["tools"]:
            status = tool.get("status")
            status_text = f"  [{status}]" if status else ""
            print(
                f"{number:>{number_width}}  "
                f"{tool['description']:<{description_width}}  "
                f"{tool['program']:<{program_width}}"
                f"{status_text}"
            )
            number += 1

    print("")
    if mode == "default":
        print(f"{'a':>{number_width}}  Assisted mode")
    else:
        print(f"{'d':>{number_width}}  Default mode")
    print(f"{0:>{number_width}}  Exit")
    print("")
    return tools


def ask_menu_selection(count: int, mode: str) -> int | str:
    toggle = "a" if mode == "default" else "d"

    while True:
        raw = input("Selection: ").strip().lower()

        if raw == toggle:
            return toggle

        try:
            selection = int(raw)
        except ValueError:
            print(f"Enter 0...{count} or '{toggle}'.")
            continue

        if 0 <= selection <= count:
            return selection

        print(f"Enter 0...{count} or '{toggle}'.")


def print_tool_header(tool: dict, mode: str) -> None:
    description = tool["description"]
    print("")
    print(description)
    print("-" * len(description))
    print("")
    print(f"{'Tool:':<12}{tool['program']}")
    print(f"{'Mode:':<12}{mode.capitalize()}")
    print("")


def add_dimension_policy(command: list[str], form: PromptForm) -> None:
    policy = form.choice(
        "Dimensions",
        {
            "grow": ("g",),
            "shrink": ("s",),
            "arbitrary": ("a",),
        },
        default="grow",
    )
    if policy == "shrink":
        command.append("-s")
    elif policy == "arbitrary":
        command.append("-a")


# ---------------------------------------------------------------------------
# Default mode
# ---------------------------------------------------------------------------

def default_image_command(program: str) -> list[str]:
    form = PromptForm(["Image"])
    image = form.required_text("Image", "[WD; Enter = back]")
    return [program, image, "-f"]


def build_default_command(tool: dict) -> list[str]:
    """Build the fast WD-based command for one tool."""
    program = tool["program"]

    if program in {"roi-select.py", "roi-aselect.py"}:
        return default_image_command(program)

    if program == "roi-manual.py":
        # The tool itself interactively asks for image dimensions and ROI.
        return [program, "-f"]

    if program == "roi-margins.py":
        # A margin is the actual operation here, so this is the one required
        # launcher question in the WD batch workflow.
        form = PromptForm(["Common margin"])
        margin = form.required_text(
            "Common margin",
            "[pixels; assisted mode for separate sides]",
        )
        return [program, "--auto", "-c", margin, "-f"]

    if program == "roi-autocrop.py":
        return [program, "--auto", "-f"]

    if program == "roi-info.py":
        return [program]

    if program == "roi-crop.py":
        return [program, "--auto", "-f"]

    if program == "roi-ini2json.py":
        return [program, "-f"]

    raise ValueError(f"no default command definition for {program}")


# ---------------------------------------------------------------------------
# Assisted mode
# ---------------------------------------------------------------------------

def assisted_roi_select(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Image",
            "Dimensions",
            "Classic selector",
            "Save selected image",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"], form.required_text("Image")]
    add_dimension_policy(command, form)

    if form.yes_no("Classic selector"):
        command.append("-c")
    if form.yes_no("Save selected image"):
        command.append("-S")
    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_aselect(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Image",
            "Threshold",
            "Marker size",
            "Direction",
            "Dimensions",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"], form.required_text("Image")]

    threshold = form.optional_text("Threshold", hint="[5]")
    if threshold not in {None, "5", "5.0"}:
        command.extend(["-t", threshold])

    marker_size = form.optional_text("Marker size", hint="[20]")
    if marker_size not in {None, "20"}:
        command.extend(["-m", marker_size])

    direction = form.choice(
        "Direction",
        {
            "both": ("b",),
            "under": ("u",),
            "over": ("o",),
        },
        default="both",
    )
    if direction == "under":
        command.append("--under")
    elif direction == "over":
        command.append("--over")

    add_dimension_policy(command, form)

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_manual(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Source",
            "Image",
            "Image dimensions",
            "Dimensions",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    source = form.choice(
        "Source",
        {
            "image": ("i",),
            "dimensions": ("d",),
        },
        default="image",
    )
    if source == "image":
        command.append(form.required_text("Image"))
    else:
        command.extend(["-d", form.required_text("Image dimensions")])

    add_dimension_policy(command, form)

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_margins(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Mode",
            "Image",
            "Common margin",
            "Left override",
            "Right override",
            "Top override",
            "Bottom override",
            "Dimensions",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    mode = form.choice(
        "Mode",
        {
            "single": ("s",),
            "batch": ("b", "auto"),
        },
        default="single",
    )
    if mode == "single":
        command.append(form.required_text("Image"))
    else:
        command.append("--auto")

    common = form.optional_text("Common margin", hint="[0]")
    if common not in {None, "0"}:
        command.extend(["-c", common])

    for label, flag in (
        ("Left override", "-l"),
        ("Right override", "-r"),
        ("Top override", "-t"),
        ("Bottom override", "-b"),
    ):
        value = form.optional_text(label, hint="[common]")
        if value is not None:
            command.extend([flag, value])

    add_dimension_policy(command, form)

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_autocrop(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Mode",
            "Image",
            "Threshold",
            "Horizontal margin",
            "Vertical margin",
            "Dimensions",
            "Full image on failure",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    mode = form.choice(
        "Mode",
        {
            "single": ("s",),
            "batch": ("b", "auto"),
        },
        default="single",
    )
    if mode == "single":
        command.append(form.required_text("Image"))
    else:
        command.append("--auto")

    threshold = form.optional_text("Threshold", hint="[0]")
    if threshold not in {None, "0", "0.0"}:
        command.extend(["-t", threshold])

    margin_x = form.optional_text("Horizontal margin", hint="[0]")
    if margin_x not in {None, "0"}:
        command.extend(["-x", margin_x])

    margin_y = form.optional_text("Vertical margin", hint="[0]")
    if margin_y not in {None, "0"}:
        command.extend(["-y", margin_y])

    add_dimension_policy(command, form)

    if mode == "batch" and form.yes_no("Full image on failure"):
        command.append("-F")

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_info(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "ROI file",
            "Show all",
            "Short numbers",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    roi_path = form.optional_text("ROI file", hint="[auto]")
    if roi_path is not None:
        command.extend(["-r", roi_path])

    if form.yes_no("Show all"):
        command.append("-a")
    if form.yes_no("Short numbers"):
        command.append("--short")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_crop(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Mode",
            "Image",
            "ROI file",
            "Use relative ROI",
            "Relative adjustment",
            "Output",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    mode = form.choice(
        "Mode",
        {
            "single": ("s",),
            "batch": ("b", "auto"),
        },
        default="single",
    )
    if mode == "single":
        command.append(form.required_text("Image"))
    else:
        command.append("--auto")

    roi_path = form.optional_text("ROI file", hint="[auto]")
    if roi_path is not None:
        command.extend(["-r", roi_path])

    if form.yes_no("Use relative ROI"):
        command.append("--relative")
        adjustment = form.choice(
            "Relative adjustment",
            {
                "none": ("n",),
                "grow": ("g",),
                "shrink": ("s",),
            },
            default="none",
        )
        if adjustment == "grow":
            command.append("-g")
        elif adjustment == "shrink":
            command.append("-s")

    if mode == "single":
        output = form.optional_text("Output", hint="[default]")
        if output is not None:
            command.extend(["-o", output])

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_roi_ini2json(tool: dict) -> list[str]:
    form = PromptForm(
        [
            "Target",
            "Delimiter",
            "Overwrite",
            "Additional arguments",
        ]
    )
    command = [tool["program"]]

    target = form.optional_text("Target", hint="[current directory]")
    if target is not None:
        command.append(target)

    delimiter = form.optional_text("Delimiter", hint="[;]")
    if delimiter not in {None, ";", "semicolon"}:
        command.extend(["--delimiter", delimiter])

    if form.yes_no("Overwrite"):
        command.append("-f")

    command.extend(form.arguments("Additional arguments"))
    return command


def assisted_camera(tool: dict) -> list[str]:
    """Future-ready builder for roi-camera.py and roi-rpicam.py."""
    form = PromptForm(["Camera arguments", "ROI-select arguments"])
    command = [tool["program"]]

    command.extend(form.arguments("Camera arguments"))
    roi_args = form.arguments("ROI-select arguments")

    if roi_args:
        command.append("--")
        command.extend(roi_args)

    return command


ASSISTED_BUILDERS = {
    "roi-select.py": assisted_roi_select,
    "roi-aselect.py": assisted_roi_aselect,
    "roi-manual.py": assisted_roi_manual,
    "roi-margins.py": assisted_roi_margins,
    "roi-autocrop.py": assisted_roi_autocrop,
    "roi-info.py": assisted_roi_info,
    "roi-crop.py": assisted_roi_crop,
    "roi-ini2json.py": assisted_roi_ini2json,
    "roi-camera.py": assisted_camera,
    "roi-rpicam.py": assisted_camera,
}


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------

def resolve_executable(program: str) -> str | None:
    """Find a program on PATH or beside this launcher/current directory."""
    found = shutil.which(program)
    if found:
        return found

    for candidate in (
        Path.cwd() / program,
        Path(__file__).resolve().parent / program,
    ):
        if candidate.is_file():
            return str(candidate)

    return None


def show_planned_tool(tool: dict, mode: str) -> None:
    print_tool_header(tool, mode)
    print("Status:      planned")
    if tool.get("roi_passthrough"):
        print("")
        print("Command model:")
        print(f"  {tool['program']} [camera arguments] -- [roi-select.py arguments]")
        print("")
        print("After capturing roi-fov.jpg:")
        print("  roi-select.py roi-fov.jpg [forwarded arguments]")
    print("")


def launch(command: list[str], *, confirm: bool) -> None:
    print("")
    print("Command:")
    print("  " + shlex.join(command))
    print("")

    if confirm:
        form = PromptForm(["Launch"])
        try:
            if not form.yes_no("Launch", default=True):
                return
        except BackRequested:
            return
        print("")

    executable = resolve_executable(command[0])
    if executable is None:
        print(f"Error: program not found: {command[0]}")
        return

    # Python scripts must be launched through the current Python interpreter.
    # This is required on Windows, where a .py file is not a native Win32
    # executable. Using sys.executable also ensures that the child tool runs
    # in the same Python environment as roiapps.py.
    if Path(executable).suffix.lower() == ".py":
        run_command = [sys.executable, executable, *command[1:]]
    else:
        run_command = [executable, *command[1:]]

    try:
        result = subprocess.run(run_command, check=False)
    except KeyboardInterrupt:
        print("\nInterrupted.")
        return
    except OSError as exc:
        print(f"Error: unable to launch {command[0]}: {exc}")
        return

    if result.returncode != 0:
        print("")
        print(f"Exit status: {result.returncode}")

    input("\nPress Enter to return to the menu...")


def main() -> int:
    args = parse_args()
    mode = "assisted" if args.assisted else "default"

    while True:
        tools = print_menu(mode)

        try:
            selection = ask_menu_selection(len(tools), mode)
        except (EOFError, KeyboardInterrupt):
            print("")
            return 0

        if selection == 0:
            return 0

        if selection == "a":
            mode = "assisted"
            continue
        if selection == "d":
            mode = "default"
            continue

        tool = tools[selection - 1]

        if tool.get("status") == "planned":
            show_planned_tool(tool, mode)
            continue

        print_tool_header(tool, mode)

        try:
            if mode == "default":
                command = build_default_command(tool)
                launch(command, confirm=False)
            else:
                builder = ASSISTED_BUILDERS[tool["program"]]
                command = builder(tool)
                launch(command, confirm=True)

        except BackRequested:
            continue
        except (EOFError, KeyboardInterrupt):
            print("")
            continue
        except (KeyError, ValueError) as exc:
            print(f"Error: {exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

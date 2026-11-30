#!/usr/bin/env python3

import os
import shutil
import subprocess

from pathlib import Path
from vyos.system import grub

ROOT_DIR = "/mnt/mmc"
BOOT_DIR = Path(ROOT_DIR) / "boot"

KEEP_DIRS = {
    "default-firmware",
    "grub",
    "efi",
}


def yes_no(prompt):
    while True:
        answer = input(prompt).strip().lower()

        if answer in ("y", "yes"):
            return True

        if answer in ("n", "no", ""):
            return False

        print("Please answer y or n.")


def reboot_system():
    print()
    print("Syncing filesystem...")
    os.sync()

    print("Rebooting...")
    subprocess.run(["reboot", "-f"])

    while True:
        pass


def mount_firmware_partition():
    mountpoint = Path(ROOT_DIR)

    mountpoint.mkdir(parents=True, exist_ok=True)

    result = subprocess.run(
        ["mountpoint", "-q", ROOT_DIR]
    )

    if result.returncode != 0:
        print("Mounting /dev/mmcblk0p3 on /mnt/mmc")

        subprocess.run(
            [
                "mount",
                "-t",
                "ext4",
                "/dev/mmcblk0p3",
                ROOT_DIR
            ],
            check=True
        )

    if not BOOT_DIR.exists():
        raise RuntimeError(
            f"Unable to locate firmware directory: {BOOT_DIR}"
        )

    print(f"Firmware partition mounted at {BOOT_DIR}")


def get_running_version():
    version_file = Path("/opt/vyatta/etc/version")

    if not version_file.exists():
        raise RuntimeError(
            f"Version file not found: {version_file}"
        )

    version = version_file.read_text().strip()

    if version.startswith("Version:"):
        version = version.split(":", 1)[1].strip()

    return version


def get_versions_to_delete():
    versions = []

    for item in sorted(BOOT_DIR.iterdir()):
        if not item.is_dir():
            continue

        if item.name in KEEP_DIRS:
            continue

        versions.append(item.name)

    return versions


def delete_installed_versions(versions):
    for version in versions:
        firmware_dir = BOOT_DIR / version

        print(f"Removing firmware: {version}")

        grub.version_del(
            version,
            root_dir=ROOT_DIR
        )

        if firmware_dir.exists():
            shutil.rmtree(firmware_dir)

        print("  Done")

def clone_default_firmware(version):
    source_dir = BOOT_DIR / "default-firmware"
    target_dir = BOOT_DIR / version

    print()
    print(f"Creating recovered firmware: {version}")

    if target_dir.exists():
        shutil.rmtree(target_dir)

    target_dir.mkdir()

    for item in source_dir.iterdir():

        if item.name in ("rw", "work"):
            continue

        src = source_dir / item.name
        dst = target_dir / item.name

        if src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)

    squashfs_files = list(target_dir.glob("*.squashfs"))

    if len(squashfs_files) != 1:
        raise RuntimeError(
            f"Expected one squashfs file in {target_dir}, found {len(squashfs_files)}"
        )

    old_squashfs = squashfs_files[0]
    new_squashfs = target_dir / f"{version}.squashfs"

    print(
        f"Renaming {old_squashfs.name} -> {new_squashfs.name}"
    )

    old_squashfs.rename(new_squashfs)


def create_grub_entry(version):
    print()
    print("Creating GRUB menu entry")

    grub.version_add(
        version_name=version,
        root_dir=ROOT_DIR
    )

    print("Updating current/default boot target")

    grub.set_current_default(
        version_name=version,
        root_dir=ROOT_DIR
    )


def main():
    print()
    print("=================================================")
    print("              IOLAN Recovery Mode")
    print("=================================================")
    print()

    mount_firmware_partition()

    version = get_running_version()

    print(f"Recovered firmware version: {version}")
    print()

    if not yes_no("Continue recovery? [y/N]: "):
        print()
        print("Recovery cancelled.")
        reboot_system()

    versions_to_delete = get_versions_to_delete()

    print()
    print("Installed firmware versions:")
    print("-------------------------------------------------")

    if versions_to_delete:
        for version_name in versions_to_delete:
            print(f"  {version_name}")
    else:
        print("  None")

    print("-------------------------------------------------")
    print()

    print("The following firmware versions will be deleted:")
    print()

    if versions_to_delete:
        for version_name in versions_to_delete:
            print(f"  {version_name}")
    else:
        print("  None")

    print()
    print("The following items will be preserved:")
    print()
    print("  default-firmware")
    print("  grub")
    print("  efi")

    print()
    print("The following firmware version will be created:")
    print()
    print(f"  {version}")
    print()

    if not yes_no("DELETE and RECOVER? [y/N]: "):
        print()
        print("Recovery cancelled.")
        reboot_system()

    print()
    print("Starting recovery...")
    print()

    delete_installed_versions(versions_to_delete)

    clone_default_firmware(version)

    create_grub_entry(version)

    print()
    print("=================================================")
    print("                Recovery Summary")
    print("=================================================")
    print()

    if versions_to_delete:
        print("Deleted firmware versions:")
        for version_name in versions_to_delete:
            print(f"  {version_name}")
    else:
        print("No firmware versions were removed.")

    print()
    print(f"Created firmware version: {version}")
    print(f"UUID: {grub.gen_version_uuid(version)}")
    print()
    print("Factory firmware preserved:")
    print("  default-firmware")
    print()
    print("Recovery completed successfully.")

    reboot_system()


if __name__ == "__main__":
    main()

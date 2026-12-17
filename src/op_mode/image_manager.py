#!/usr/bin/env python3
#
# Copyright VyOS maintainers and contributors <maintainers@vyos.io>
#
# This file is part of VyOS.
#
# VyOS is free software: you can redistribute it and/or modify it under the
# terms of the GNU General Public License as published by the Free Software
# Foundation, either version 3 of the License, or (at your option) any later
# version.
#
# VyOS is distributed in the hope that it will be useful, but WITHOUT ANY
# WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
# FOR A PARTICULAR PURPOSE. See the GNU General Public License for more
# details.
#
# You should have received a copy of the GNU General Public License along with
# VyOS. If not, see <https://www.gnu.org/licenses/>.

from argparse import ArgumentParser, Namespace
from ctypes import CDLL, get_errno
from functools import wraps
from os import strerror, sync
from pathlib import Path
from shutil import copy, copytree, disk_usage, rmtree
from sys import exit
from typing import Optional, Literal, TypeAlias, get_args

from vyos.flavor import get_image_dm_verity, get_image_secure_grub
from vyos.system import disk, grub, image, compat
from vyos.utils.io import ask_yes_no, select_entry
from vyos.utils.process import rc_cmd

SET_IMAGE_LIST_MSG: str = 'The following images are available:'
SET_IMAGE_PROMPT_MSG: str = 'Select an image to set as default:'
DELETE_IMAGE_LIST_MSG: str = 'The following images are installed:'
DELETE_IMAGE_PROMPT_MSG: str = 'Select an image to delete:'
MSG_DELETE_IMAGE_RUNNING: str = 'Currently running image cannot be deleted; reboot into another image first'
MSG_DELETE_IMAGE_DEFAULT: str = 'Default image cannot be deleted; set another image as default first'
FACTORY_IMAGE_NAME: str = 'default-firmware'
SET_FACTORY_LIST_MSG: str = 'The following images are available:'
SET_FACTORY_PROMPT_MSG: str = 'Select an image to copy as the factory-default image:'
# Same key the enforcing GRUB core embeds (vyos-build 25-igos-grub-core.chroot)
BOOT_SIGNING_PUBKEY: str = '/gpgkeys/perle.pubkey.bin'
AT_FDCWD: int = -100
RENAME_EXCHANGE: int = 2

ConsoleType: TypeAlias = Literal['tty', 'ttyS', 'ttyAMA']


def exchange_paths(path_a: Path, path_b: Path) -> None:
    """Atomically swap two existing paths (renameat2 RENAME_EXCHANGE).

    A power cut leaves either the old or the new layout on disk, never a state
    where one of them is missing.
    """
    libc = CDLL(None, use_errno=True)
    if libc.renameat2(AT_FDCWD, bytes(path_a), AT_FDCWD, bytes(path_b),
                      RENAME_EXCHANGE) != 0:
        errno = get_errno()
        raise OSError(errno, strerror(errno), str(path_a), None, str(path_b))


def sync_after(func):
    """Flush all writes to disk after func returns or exits.

    Placed outside @compat.grub_cfg_update so the grub.cfg it may render is
    flushed too. A unit power-cycled before the kernel writes back the page
    cache (up to ~30 s) can otherwise be left with empty boot files.
    """
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        finally:
            sync()
    return wrapper


def verify_boot_signatures(image_dir: Path) -> None:
    """Check the detached signatures GRUB enforces on secure_grub images.

    The enforcing GRUB refuses to load a kernel, initrd or dtb whose .sig does
    not verify, so a factory image that fails here would not boot.

    Raises:
        RuntimeError: on a missing or bad signature, or a missing trusted key
    """
    if not Path(BOOT_SIGNING_PUBKEY).is_file():
        raise RuntimeError(f'trusted boot key {BOOT_SIGNING_PUBKEY} not found')
    artifacts: list[Path] = [image_dir / 'vmlinuz', image_dir / 'initrd.img']
    artifacts += sorted((image_dir / 'dtb').glob('*.dtb'))
    for artifact in artifacts:
        signature: Path = artifact.with_name(f'{artifact.name}.sig')
        if not artifact.is_file() or not signature.is_file():
            raise RuntimeError(f'{artifact.name} or its signature is missing')
        rc, _ = rc_cmd(['gpgv', '--keyring', BOOT_SIGNING_PUBKEY,
                        signature.as_posix(), artifact.as_posix()])
        if rc != 0:
            raise RuntimeError(f'bad signature on {artifact.name}')


def annotate_list(images_list: list[str]) -> list[str]:
    """Annotate list of images with additional info

    Args:
        images_list (list[str]): a list of image names

    Returns:
        dict[str, str]: a dict of annotations indexed by image name
    """
    running = image.get_running_image()
    default = image.get_default_image()
    annotated = {}
    for image_name in images_list:
        annotated[image_name] = f'{image_name}'
    if running in images_list:
        annotated[running] = annotated[running] + ' (running)'
    if default in images_list:
        annotated[default] = annotated[default] + ' (default boot)'
    return annotated

def define_format(images):
    annotated = annotate_list(images)
    def format_selection(image_name):
        return annotated[image_name]
    return format_selection

@sync_after
@compat.grub_cfg_update
def delete_image(image_name: Optional[str] = None,
                 no_prompt: bool = False) -> None:
    """Remove installed image files and boot entry

    Args:
        image_name (str): a name of image to delete
    """
    available_images: list[str] = grub.version_list()
    format_selection = define_format(available_images)
    if image_name is None:
        if no_prompt:
            exit('An image name is required for delete action')
        else:
            image_name = select_entry(available_images,
                                      DELETE_IMAGE_LIST_MSG,
                                      DELETE_IMAGE_PROMPT_MSG,
                                      format_selection)
    if image_name == image.get_running_image():
        exit(MSG_DELETE_IMAGE_RUNNING)
    if image_name == image.get_default_image():
        exit(MSG_DELETE_IMAGE_DEFAULT)
    if image_name not in available_images:
        exit(f'The image "{image_name}" cannot be found')
    persistence_storage: str = disk.find_persistence()
    if not persistence_storage:
        exit('Persistence storage cannot be found')

    if (not no_prompt and
        not ask_yes_no(f'Do you really want to delete the image {image_name}?',
                       default=False)):
        exit()

    # remove files and menu entry
    version_path: Path = Path(f'{persistence_storage}/boot/{image_name}')
    try:
        rmtree(version_path)
        grub.version_del(image_name, persistence_storage)
        print(f'The image "{image_name}" was successfully deleted')
    except Exception as err:
        exit(f'Unable to remove the image "{image_name}": {err}')

    # remove LUKS volume if it exists
    luks_path: Path = Path(f'{persistence_storage}/luks/{image_name}')
    if luks_path.is_file():
        try:
            luks_path.unlink()
            print(f'The encrypted config for "{image_name}" was successfully deleted')
        except Exception as err:
            exit(f'Unable to remove the encrypted config for "{image_name}": {err}')


@sync_after
@compat.grub_cfg_update
def set_image(image_name: Optional[str] = None,
              prompt: bool = True) -> None:
    """Set default boot image

    Args:
        image_name (str): an image name
    """
    available_images: list[str] = grub.version_list()
    format_selection = define_format(available_images)
    if image_name is None:
        if not prompt:
            exit('An image name is required for set action')
        else:
            image_name = select_entry(available_images,
                                      SET_IMAGE_LIST_MSG,
                                      SET_IMAGE_PROMPT_MSG,
                                      format_selection)
    if image_name == image.get_default_image():
        exit(f'The image "{image_name}" already configured as default')
    if image_name not in available_images:
        exit(f'The image "{image_name}" cannot be found')
    persistence_storage: str = disk.find_persistence()
    if not persistence_storage:
        exit('Persistence storage cannot be found')

    # set default boot image
    try:
        # PSL - grub.set_default(image_name, persistence_storage)
        grub.set_current_default(image_name, persistence_storage)
        print(f'The image "{image_name}" is now default boot image')
    except Exception as err:
        exit(f'Unable to set default image "{image_name}": {err}')


@sync_after
@compat.grub_cfg_update
def set_factory_image(image_name: Optional[str] = None,
                      no_prompt: bool = False) -> None:
    """Copy an installed image over the factory-default (recovery) image.

    Produces a standalone, configuration-less copy (squashfs + kernel + initrd,
    no rw/ overlay) so the factory image survives deletion of the source image
    and localized corruption. Its dm-verity verdict follows the SOURCE image
    (image-intrinsic): a verity source yields a verity factory image, a
    non-verity source a non-verity one.
    """
    available_images: list[str] = [name for name in grub.version_list()
                                   if name != FACTORY_IMAGE_NAME]
    format_selection = define_format(available_images)
    if image_name is None:
        if no_prompt:
            exit('An image name is required to set the factory-default image')
        image_name = select_entry(available_images,
                                  SET_FACTORY_LIST_MSG,
                                  SET_FACTORY_PROMPT_MSG,
                                  format_selection)
    if image_name not in available_images:
        exit(f'The image "{image_name}" cannot be found')

    persistence_storage: str = disk.find_persistence()
    if not persistence_storage:
        exit('Persistence storage cannot be found')

    source_dir: Path = Path(f'{persistence_storage}/boot/{image_name}')
    source_squashfs: Path = source_dir / f'{image_name}.squashfs'
    if not source_squashfs.is_file():
        exit(f'The image "{image_name}" has no squashfs at {source_squashfs}')

    if (not no_prompt and not ask_yes_no(
            f'This copies "{image_name}" over the factory-default (recovery) '
            'image, without any configuration. Continue?', default=False)):
        exit()

    # Build the new copy alongside the current factory image and swap it in only
    # at the end, so a failed copy never destroys the existing recovery image.
    needed: int = source_squashfs.stat().st_size + 100 * 1024**2
    free: int = disk_usage(persistence_storage).free
    if free < needed:
        exit(f'Not enough free space for the factory image: need ~'
             f'{needed // 1024**2} MiB, have {free // 1024**2} MiB')

    # dm-verity verdict of the SOURCE image (image-intrinsic). The running
    # image's own squashfs is busy (loop-mounted), so read the running flavor
    # directly; otherwise mount the source squashfs and read its flavor.
    if image_name == image.get_running_image():
        source_dm_verity = get_image_dm_verity()
    else:
        source_dm_verity = image.image_dm_verity(source_squashfs.as_posix())

    factory_dir: Path = Path(f'{persistence_storage}/boot/{FACTORY_IMAGE_NAME}')
    # A leftover from a power cut is removed at boot by vyos-router.
    staging_dir: Path = Path(
        f'{persistence_storage}/boot/.{FACTORY_IMAGE_NAME}.new')

    print(f'Copying "{image_name}" as the factory-default image...')
    try:
        if staging_dir.exists():
            rmtree(staging_dir)
        staging_dir.mkdir(parents=True)
        # Boot artifacts only -- squashfs, kernel, initrd and their detached
        # signatures. Deliberately NO rw/ overlay, so the factory image carries
        # no configuration.
        copy(source_squashfs.as_posix(),
             (staging_dir / f'{FACTORY_IMAGE_NAME}.squashfs').as_posix())
        for artifact in ('vmlinuz', 'vmlinuz.sig',
                         'initrd.img', 'initrd.img.sig'):
            source_artifact: Path = source_dir / artifact
            if source_artifact.is_file():
                copy(source_artifact.as_posix(),
                     (staging_dir / artifact).as_posix())
        # Per-image DTBs: the GRUB menuentry loads
        # /boot/default-firmware/dtb/${prod_id}-${model}.dtb (has_dtb), so the
        # factory image needs its own dtb/ tree or it will not boot on platforms
        # that ship model DTBs (e.g. am64x).
        source_dtb: Path = source_dir / 'dtb'
        if source_dtb.is_dir():
            copytree(source_dtb.as_posix(),
                     (staging_dir / 'dtb').as_posix(),
                     dirs_exist_ok=True, symlinks=True)
        # Refuse a copy the enforcing GRUB would reject, while the current
        # factory image is still intact.
        if get_image_secure_grub():
            verify_boot_signatures(staging_dir)
        # The new copy must be on disk before it replaces the factory image.
        print('Writing the factory-default image to disk...')
        sync()
        if factory_dir.exists():
            # Staging now holds the old factory image.
            exchange_paths(staging_dir, factory_dir)
        else:
            staging_dir.rename(factory_dir)
        sync()
        rmtree(staging_dir, ignore_errors=True)
    except Exception as err:
        rmtree(staging_dir, ignore_errors=True)
        exit(f'Unable to build the factory-default image: {err}')

    # Point the factory boot entry at the new image, carrying the SOURCE's
    # dm-verity verdict so a verity source boots verity (and non-verity boots
    # plainly).
    try:
        grub.version_add(FACTORY_IMAGE_NAME, persistence_storage,
                         dm_verity=source_dm_verity)
        grub.set_factory_default(FACTORY_IMAGE_NAME, persistence_storage)
    except Exception as err:
        exit(f'Factory image copied but updating its boot entry failed: {err}')

    print(f'"{image_name}" is now the factory-default image')


@sync_after
@compat.grub_cfg_update
def rename_image(name_old: str, name_new: str) -> None:
    """Rename installed image

    Args:
        name_old (str): old name
        name_new (str): new name
    """
    if name_old == image.get_running_image():
        exit('Currently running image cannot be renamed')
    available_images: list[str] = grub.version_list()
    if name_old not in available_images:
        exit(f'The image "{name_old}" cannot be found')
    if name_new in available_images:
        exit(f'The image "{name_new}" already exists')
    if not image.validate_name(name_new):
        exit(f'The image name "{name_new}" is not allowed')

    persistence_storage: str = disk.find_persistence()
    if not persistence_storage:
        exit('Persistence storage cannot be found')

    if not ask_yes_no(
            f'Do you really want to rename the image {name_old} '
            f'to the {name_new}?',
            default=False):
        exit()

    try:
        # replace default boot item
        if name_old == image.get_default_image():
            grub.set_default(name_new, persistence_storage)

        # rename files and dirs
        old_path: Path = Path(f'{persistence_storage}/boot/{name_old}')
        new_path: Path = Path(f'{persistence_storage}/boot/{name_new}')
        old_path.rename(new_path)

        # replace boot item
        grub.version_del(name_old, persistence_storage)
        grub.version_add(name_new, persistence_storage)

        print(f'The image "{name_old}" was renamed to "{name_new}"')
    except Exception as err:
        exit(f'Unable to rename image "{name_old}" to "{name_new}": {err}')

    # rename LUKS volume if it exists
    old_luks_path: Path = Path(f'{persistence_storage}/luks/{name_old}')
    if old_luks_path.is_file():
        try:
            new_luks_path: Path = Path(f'{persistence_storage}/luks/{name_new}')
            old_luks_path.rename(new_luks_path)
            print(f'The encrypted config for "{name_old}" was successfully renamed to "{name_new}"')
        except Exception as err:
            exit(f'Unable to rename the encrypted config for "{name_old}" to "{name_new}": {err}')


@sync_after
@compat.grub_cfg_update
def set_console_type(console_type: ConsoleType) -> None:
    console_choice = get_args(ConsoleType)
    if console_type not in console_choice:
        exit(f'console type \'{console_type}\' not available')

    grub.set_console_type(console_type)


def list_images() -> None:
    """Print list of available images for CLI hints"""
    images_list: list[str] = grub.version_list()
    for image_name in images_list:
        print(image_name)


def list_console_types() -> None:
    """Print list of console types for CLI hints"""
    console_types: list[str] = list(get_args(ConsoleType))
    for console_type in console_types:
        print(console_type)


def parse_arguments() -> Namespace:
    """Parse arguments

    Returns:
        Namespace: a namespace with parsed arguments
    """
    parser: ArgumentParser = ArgumentParser(description='Manage system images')
    parser.add_argument('--action',
                        choices=['delete', 'set', 'set_factory',
                                 'set_console_type', 'rename', 'list',
                                 'list_console_types'],
                        required=True,
                        help='action to perform with an image')
    parser.add_argument('--no-prompt', action='store_true',
                        help='perform action non-interactively')
    parser.add_argument(
        '--image-name',
        help=
        'a name of an image to add, delete, install, rename, or set as default')
    parser.add_argument('--image-new-name', help='a new name for image')
    parser.add_argument('--console-type', help='console type for boot')
    args: Namespace = parser.parse_args()
    # Validate arguments
    if args.action == 'rename' and (not args.image_name or
                                    not args.image_new_name):
        exit('Both old and new image names are required for rename action')

    return args


if __name__ == '__main__':
    try:
        args: Namespace = parse_arguments()
        if args.action == 'delete':
            delete_image(args.image_name, args.no_prompt)
        if args.action == 'set':
            set_image(args.image_name)
        if args.action == 'set_factory':
            set_factory_image(args.image_name, args.no_prompt)
        if args.action == 'set_console_type':
            set_console_type(args.console_type)
        if args.action == 'rename':
            rename_image(args.image_name, args.image_new_name)
        if args.action == 'list':
            list_images()
        if args.action == 'list_console_types':
            list_console_types()

        exit()

    except KeyboardInterrupt:
        print('Stopped by Ctrl+C')
        exit()

    except Exception as err:
        exit(f'{err}')

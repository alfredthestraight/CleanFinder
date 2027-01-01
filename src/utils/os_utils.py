import pandas as pd
from pathlib import Path
from typing import Callable
import os
import errno
import stat
import shutil
import shlex
import icnsutil
import datetime
import plistlib
import threading
import time

import numpy as np
import subprocess
import tempfile
from send2trash import send2trash
from os import listdir
from os.path import isfile, join
import LaunchServices as ls
from Foundation import (NSURL, NSURLLocalizedTypeDescriptionKey, NSURLEffectiveIconKey,
                        NSURLIsHiddenKey, NSBundle)
from AppKit import NSBitmapImageRep, NSWorkspace
import io
# See other item details available in:
# https://developer.apple.com/documentation/foundation/nsurlresourcekey
from PySide6.QtCore import QDir
from PySide6.QtWidgets import QApplication, QLabel, QFrame, QItemDelegate
from PIL import Image, ImageCms
pillow_profile = ImageCms.createProfile("sRGB")

from src.shared.vars import conf_manager as conf, extensions_to_icons_mapper, logger as logger
from src.shared.locations import SYSTEM_ROOT_DIR, ICONS_DIR
from src.utils.utils import get_max_integer_suffix_among_strings_with_prefix, \
    search_all_key_paths_in_dict



"""
File & path string manipulation/extraction functions
"""


def get_last_part_in_path(path: str) -> str:
    return Path(path).name


def parent_directory(directory_path: str) -> str:
    return str(Path(directory_path).parent.absolute())


def list_all_subpaths_in_path(full_path: str) -> list[str]:
    splt_path = full_path.split(os.sep)
    splt_path = [x for x in splt_path if x != '']
    all_subpaths = [SYSTEM_ROOT_DIR + os.sep.join(splt_path[0:x])
                    for x in range(1, len(splt_path)+1)]
    return all_subpaths


def resize_and_save_png_file(png_file_path: str, new_width=30, new_height=30):
    foo = Image.open(png_file_path)
    foo = foo.resize((new_width, new_height))
    foo.save(png_file_path, quality=95)


def extract_filename_from_path(path: str, include_extension: bool = True) -> str:
    if include_extension:
        return Path(path).name
    else:
        return Path(path).stem


def extract_extension_from_path(path: str) -> str:
    if Path(path).is_dir() or '.' not in str(path):
        return ''
    path_suff = str(path).split(os.sep)[-1:][0]
    extension = path_suff.split('.')[-1:][0]
    return extension


def extract_extension_from_name(file_name: str) -> str:
    """
    extract_extension_from_path for a caller that already knows the item is not a directory -
    same result, without the is_dir() stat.
    """
    if '.' not in file_name:
        return ''
    return file_name.split('.')[-1:][0]


# E.g., "...Desktop/file.txt" -> "...Desktop"
def extract_parent_path_from_path(path: str) -> str:
    return Path(path).parent.__str__()


def is_dir(path: str) -> bool:
    return Path(path).is_dir()


def get_root_dir() -> str:
    return os.path.abspath(os.sep)


def is_root(path) -> bool:
    return path == SYSTEM_ROOT_DIR


def remove_extension_from_filename(filename: str) -> str:
    stripped_filename = filename.replace('.' + extract_extension_from_path(filename), '')
    if stripped_filename == '':
        return filename
    else:
        return stripped_filename


def is_subfolder_descendant_of_folder(subfolder: str, folder: str):
    return subfolder.startswith(folder + '/')


"""
Item sizes
"""


def folder_size(path: str = '.') -> int:
    total = 0
    for entry in os.scandir(path):
        if entry.is_file():
            total += entry.stat().st_size
        elif entry.is_dir():
            total += folder_size(entry.path)
    return total


def beautify_bytes_size(size_in_bytes: int) -> str:
    if size_in_bytes < 1024:
        return size_in_bytes, "bytes", f"{size_in_bytes} bytes"
    elif size_in_bytes < 1024**2:
        return size_in_bytes/1024, "KB", f"{size_in_bytes/1024:.0f} KB"
    elif size_in_bytes < 1024**3:
        return size_in_bytes/1024**2, "MB", f"{size_in_bytes/1024**2:.1f} MB"
    else:
        return size_in_bytes/1024**3, "GB", f"{size_in_bytes/1024**3:.1f} GB"


def get_item_size_pretty(fs) -> str:
    bytes = 0
    if isinstance(fs, str):
        fs = [fs]
    for f in fs:
        if os.path.isdir(f):
            bytes = bytes + get_folder_size_bytes(f)
        else:
            bytes = bytes + os.path.getsize(f)

    return beautify_bytes_size(bytes)



def get_folder_size_bytes(folder_path: str) -> int:
    total_size = 0
    stack = [folder_path]
    while stack:
        current_path = stack.pop()
        try:
            scandir = os.scandir(current_path)
        except:
            print(1)
        for entry in scandir:
            try:
                if entry.is_file():
                    total_size += os.path.getsize(entry.path)
                elif entry.is_dir():
                    stack.append(entry.path)
            except:
                print(1)
    return total_size


def size_bytes_to_string(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} bytes"
    elif size_bytes < 1024**2:
        return f"{size_bytes/1024:.0f} KB"
    elif size_bytes < 1024**3:
        return f"{size_bytes/1024**2:.1f} MB"
    else:
        return f"{size_bytes/1024**3:.1f} GB"


def size_string_to_bytes(size: str) -> float:
    size_num = float(size.split(' ')[0])
    size_scale = size.split(' ')[1]
    if size_scale == 'KB':
        return size_num * 1024
    elif size_scale == 'MB':
        return size_num * 1024**2
    elif size_scale == 'GB':
        return size_num * 1024**3
    else:
        return size_num


def get_path_size(path: str):
    return Path(path).stat().st_size




"""
Items info
"""

def get_file_type(file_path: str) -> str:
    url = NSURL.fileURLWithPath_(file_path)
    return str(url.getResourceValue_forKey_error_(None, NSURLLocalizedTypeDescriptionKey, None)[1])


def is_hidden(file_path: str) -> bool:
    url = NSURL.fileURLWithPath_(file_path)
    return url.getResourceValue_forKey_error_(None, NSURLIsHiddenKey, None)[1]


def is_hidden_from_stat(file_name: str, stat_result) -> bool:
    """
    Same answer as is_hidden(), from a stat() the caller already has. That is what
    NSURLIsHiddenKey reports - a leading dot, or the UF_HIDDEN flag - and it saves an
    Objective-C round trip per item when listing a directory.
    """
    if file_name.startswith('.'):
        return True
    return bool(getattr(stat_result, 'st_flags', 0) & stat.UF_HIDDEN)


# get_file_type asks Launch Services for a localized type description, which is a per-UTI answer
# and therefore identical for every item sharing an extension. Listing a directory used to pay
# that round trip once per item.
_file_type_cache = {}


def get_file_type_cached(file_path: str, is_dir: bool) -> str:
    """Memoized get_file_type, keyed by what actually determines the answer."""
    extension = os.path.splitext(file_path)[1].lower()
    if extension == '':
        # Without an extension Launch Services falls back to inspecting the item itself, so two
        # extensionless files can legitimately differ ("Document" vs "Unix Executable File").
        # Nothing to key on, so these are asked individually.
        return get_file_type(file_path)
    cache_key = (extension, is_dir)
    if cache_key not in _file_type_cache:
        _file_type_cache[cache_key] = get_file_type(file_path)
    return _file_type_cache[cache_key]


def get_file_apps_info(path: str, output_uti: bool = False):
    url = NSURL.fileURLWithPath_(path)
    if url is None:
        return None, None, None
    defaultApp = ls.LSGetApplicationForURL(url, ls.kLSRolesAll, None, None)[-1]
    allApps = ls.LSCopyApplicationURLsForURL(url, ls.kLSRolesAll)
    OSStatus, infos = ls.LSCopyItemInfoForURL(url, ls.kLSRequestAllInfo, None)
    if output_uti:  # UTI from extension
        uti = None
        if infos[3] is not None:
            uti = ls.UTTypeCreatePreferredIdentifierForTag(ls.kUTTagClassFilenameExtension,
                                                           infos[3],
                                                           ls.kUTTypeData)
        if uti is None:
            # No file extension, so try OSType
            typeString = ls.UTCreateStringForOSType(infos.filetype)
            if typeString is not None:
                uti = ls.UTTypeCreatePreferredIdentifierForTag(ls.kUTTagClassOSType,
                                                               typeString,
                                                               ls.kUTTypeData)
            else:
                uti = None
        return defaultApp, allApps, uti
    else:
        return defaultApp, allApps


def get_apps_capable_of_opening_file(path: str) -> list[str]:
    """Full paths of every installed app that macOS considers able to open `path`.

    Asks Launch Services (the macOS database recording which app handles which file type)
    through NSWorkspace, so the result matches the list Finder's own "Open with" submenu
    shows. The app macOS would use by default is placed first; the rest are sorted by name.
    Works for directories too (Finder, terminals, editors...).

    Returns an empty list if the path cannot be queried, so callers can fall back to the
    "choose an app yourself" dialog.
    """
    try:
        url = NSURL.fileURLWithPath_(path)
        if url is None:
            return []
        workspace = NSWorkspace.sharedWorkspace()
        app_paths = [str(app_url.path())
                     for app_url in (workspace.URLsForApplicationsToOpenURL_(url) or [])]
        default_app_url = workspace.URLForApplicationToOpenURL_(url)
        default_app_path = str(default_app_url.path()) if default_app_url is not None else None
        app_paths = drop_copies_with_same_name_and_version(app_paths, default_app_path)
        app_paths.sort(key=lambda app_path: get_app_display_name(app_path).lower())

        # URLsForApplicationsToOpenURL_ does not promise any particular order, so the default
        # app is looked up separately and moved to the front.
        if default_app_path is not None:
            if default_app_path in app_paths:
                app_paths.remove(default_app_path)
            app_paths.insert(0, default_app_path)
        return app_paths
    except Exception:
        logger.exception(f"get_apps_capable_of_opening_file failed for {path}")
        return []


def get_app_display_name(app_path: str) -> str:
    """'/Applications/Microsoft Word.app' -> 'Microsoft Word'."""
    name = os.path.basename(app_path.rstrip(os.sep))
    return name[:-4] if name.lower().endswith('.app') else name


def get_app_bundle_version(app_path: str):
    """The version an app declares in its Info.plist (e.g. '0.21.0'), or None if unreadable."""
    try:
        bundle = NSBundle.bundleWithPath_(app_path)
        info = bundle.infoDictionary() if bundle is not None else None
        if not info:
            return None
        version = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion")
        return str(version) if version else None
    except Exception:
        logger.exception(f"get_app_bundle_version failed for {app_path}")
        return None


def _paths_whose_display_name_repeats(app_paths: list[str]) -> set[str]:
    names = [get_app_display_name(app_path).lower() for app_path in app_paths]
    return {app_path for app_path, name in zip(app_paths, names) if names.count(name) > 1}


def drop_copies_with_same_name_and_version(app_paths: list[str], default_app_path,
                                           get_version: Callable = None) -> list[str]:
    """Keep one path per (app name, version), so the "Open with" menu has no identical entries.

    Several copies of one app can be registered with macOS (e.g. the installed one plus copies
    inside still-mounted installer disk images). Copies with the same name but different
    versions are all kept, since the menu tells them apart by version. Among copies with the
    same name and version, the one kept is: the default app for the file if it is one of them,
    else the first one not under /Volumes/, else the first. Original order is preserved.
    """
    get_version = get_version or get_app_bundle_version
    repeated = _paths_whose_display_name_repeats(app_paths)
    groups = {}
    for app_path in app_paths:
        if app_path in repeated:
            key = (get_app_display_name(app_path).lower(), get_version(app_path))
        else:
            key = (app_path,)
        groups.setdefault(key, []).append(app_path)

    paths_to_keep = set()
    for copies in groups.values():
        if default_app_path in copies:
            paths_to_keep.add(default_app_path)
        else:
            not_on_mounted_volume = [p for p in copies if not p.startswith('/Volumes/')]
            paths_to_keep.add((not_on_mounted_volume or copies)[0])
    return [app_path for app_path in app_paths if app_path in paths_to_keep]


def get_open_with_menu_labels(app_paths: list[str], get_version: Callable = None) -> list[str]:
    """One "Open with" menu label per app path, in the same order.

    Like Finder: an app whose name appears once is shown by name ('WordCraft'); when the name
    appears more than once each copy is shown with its version ('WordCraft (0.21.0)').
    """
    get_version = get_version or get_app_bundle_version
    repeated = _paths_whose_display_name_repeats(app_paths)
    labels = []
    for app_path in app_paths:
        label = get_app_display_name(app_path)
        if app_path in repeated:
            version = get_version(app_path)
            if version:
                label = f"{label} ({version})"
        labels.append(label)
    return labels


def resolve_typed_path(typed_path: str):
    """The existing path a user's typed/pasted text refers to, or None if there is none.

    Candidates are tried in order, so anything that worked before still works:
      1. exactly what was typed - a real file or folder name may legitimately start or
         end with a space, so the raw text gets first refusal;
      2. with a leading '~' expanded to the home folder ('~/Library', '~someone/Docs') -
         the shell does this expansion, the filesystem does not;
      3. and 4. the same two with surrounding whitespace trimmed, which a pasted path
         often carries.
    """
    trimmed = typed_path.strip()
    candidates = [typed_path, os.path.expanduser(typed_path),
                  trimmed, os.path.expanduser(trimmed)]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def is_path_an_app(path: str) -> bool:
    return Path(path).is_dir() and path[-4:].lower() == '.app'


def get_item_date_modified(path: str) -> str:
    return datetime.datetime.fromtimestamp(os.path.getmtime(path)).strftime(conf.DATE_FORMAT)


def is_read_only(path: str) -> bool:
    # Check if the file or folder is readable
    readable = os.access(path, os.R_OK)
    # Check if the file or folder is writable
    writable = os.access(path, os.W_OK)

    # If it's readable but not writable, it's read-only
    if readable and not writable:
        return True
    return False


"""
Icons
"""


# A dead network mount (an abandoned WebDAV/SMB/AFP volume left under /Volumes after
# its server went away) keeps answering stat() with a multi-minute kernel timeout rather
# than an error. Probing such a path from the UI thread freezes the whole app, so any
# probe of a user-supplied path gets a short deadline instead of waiting it out.
UNREACHABLE_PATH_TIMEOUT = 1.0

# Marks a probe that finished with an error, to tell it apart from one that never
# answered at all. Errors are dropped (a caller's `how='left'` merge handles the gap);
# non-answers get a fallback, since the item itself is still worth showing.
_PROBE_FAILED = object()


def _probe_paths_with_deadline(paths_list: list[str], timeout: float) -> dict:
    """
    Resolve every path's icon-type string, giving up on the ones that don't answer
    within `timeout`. All probes run at once, so the deadline is paid once overall
    rather than once per path. Threads left behind on a dead mount are daemons: they
    unblock when the kernel times out, and never hold up interpreter shutdown.
    """
    answers = {}
    lock = threading.Lock()

    def probe(path):
        try:
            icon_type = get_type_as_icon_string(Path(path))
        except Exception:
            with lock:
                answers[path] = _PROBE_FAILED
            return
        with lock:
            answers[path] = icon_type

    probes = [threading.Thread(target=probe, args=(p,), daemon=True) for p in paths_list]
    for p in probes:
        p.start()
    deadline = time.monotonic() + timeout
    for p in probes:
        p.join(max(0.0, deadline - time.monotonic()))

    with lock:
        return dict(answers)


def get_icon_names(paths_list: list[str],
                   timeout: float = UNREACHABLE_PATH_TIMEOUT) -> dict:
    answers = _probe_paths_with_deadline(paths_list, timeout)
    types = {}
    for x in paths_list:
        answer = answers.get(x, None)
        if answer is None:
            # Never answered - an unreachable mount. Show it as a folder rather than
            # dropping the item, so a bookmark to an offline volume stays visible.
            logger.warning("get_icon_names: no answer for '" + str(x) +
                           "' within " + str(timeout) + "s - treating as unreachable")
            types[x] = conf.FOLDER_ICON_NAME
        elif answer is not _PROBE_FAILED:
            types[x] = answer
    return types


def is_reachable_path(path: str, timeout: float = UNREACHABLE_PATH_TIMEOUT) -> bool:
    """
    Whether `path` exists and answers within `timeout`. False for a path sitting on a
    mount that has stopped responding - letting callers refuse to navigate there
    instead of blocking the UI thread on it.
    """
    answer = []
    lock = threading.Lock()

    def probe():
        try:
            exists = os.path.exists(path)
        except Exception:
            exists = False
        with lock:
            answer.append(exists)

    t = threading.Thread(target=probe, daemon=True)
    t.start()
    t.join(timeout)
    with lock:
        if not answer:
            logger.warning("is_reachable_path: '" + str(path) + "' did not answer within " +
                           str(timeout) + "s - treating as unreachable")
            return False
        return answer[0]


def extract_extensions_and_icons(x):
    if 'CFBundleTypeIconFile' in x.keys():
        if '.icns' not in x['CFBundleTypeIconFile']:
            x['CFBundleTypeIconFile'] = x['CFBundleTypeIconFile'] + '.icns'
        return (x['CFBundleTypeExtensions'], x['CFBundleTypeIconFile'])
    else:
        return x['CFBundleTypeExtensions']


def read_CFBundleIconFile(app_path: str):
    try:
        app_plist_path = os.path.join(app_path, 'Contents', 'Info.plist')
        with open(app_plist_path, "rb") as f:
            r = plistlib.load(f)
        # icon_file_name = search_all_key_paths_in_dict(r, 'CFBundleIconFile') + '.icns'
        CFBundleIconFile = r['CFBundleIconFile']
        if CFBundleIconFile[-5:] == '.icns':
            return os.path.join(app_path, 'Contents', 'Resources', r['CFBundleIconFile'])
        else:
            return os.path.join(app_path, 'Contents', 'Resources', r['CFBundleIconFile'] + '.icns')
    except:
        return None


def read_extensions_and_icons_from_CFBundleTypeExtensions(app_path_name: str):
    try:
        with open(os.path.join(app_path_name, 'Contents/Info.plist'), 'rb') as r:
            r = plistlib.loads(r.read(), fmt=None)
        value_data = search_all_key_paths_in_dict(r, 'CFBundleTypeExtensions')
        return [extract_extensions_and_icons(r[x[0]][x[1]]) for x in value_data]
    except:
        return []


def get_file_icon(file_path: str):
    url = NSURL.fileURLWithPath_(file_path)
    return url.getResourceValue_forKey_error_(None, NSURLEffectiveIconKey, None)


# The set of extensions we have an icon for, rebuilt only when the mapper changes. Building it
# per item meant a 400+ element set() per row on every directory listing.
_usable_icon_extensions_cache = {'num_rows': -1, 'extensions': frozenset()}


def usable_icon_extensions() -> frozenset:
    icons_df = extensions_to_icons_mapper.USABLE_EXTENSIONS_AND_ICONS_DF
    if _usable_icon_extensions_cache['num_rows'] != len(icons_df):
        _usable_icon_extensions_cache['num_rows'] = len(icons_df)
        # Only the extensions an icon was actually found for. Choosing a default app for a
        # file type records that app even when it has no icon to show, and reporting such
        # an extension as its own icon type would send the table looking for a <type>.png
        # that was never written - painting nothing rather than the generic file icon.
        _usable_icon_extensions_cache['extensions'] = \
            frozenset(icons_df[icons_df['icon_full_path_exists'].eq(True)]['extension'])
    return _usable_icon_extensions_cache['extensions']


def get_type_as_icon_string(path: str, is_dir: bool = None, extension: str = None) -> str:
    """
    Used to identify which icon is relevant to present next to the item
    Examples:
    '.../data.txt' -> 'txt'
    '.../myFolder' -> '_folder_'
    '.../myFile.some_strange_extension' -> '_file_'

    is_dir / extension let a caller that already knows them skip the stat() this would
    otherwise do - worth passing when listing a whole directory.
    """
    if is_dir is None:
        is_dir = Path(path).is_dir()
    if is_dir:
        return conf.FOLDER_ICON_NAME
    if extension is None:
        extension = extract_extension_from_path(path)
    if extension not in usable_icon_extensions():
        return conf.FILE_ICON_NAME
    else:
        return extension


def nsimage_to_pil(ns_image):
    # Get NSBitmapImageRep representation of NSImage
    ns_image_data = ns_image.TIFFRepresentation()
    bitmap_image = NSBitmapImageRep.imageRepWithData_(ns_image_data)

    # Convert NSBitmapImageRep to raw bytes
    tiff_data = bitmap_image.TIFFRepresentation()

    # Use Pillow to read the TIFF bytes
    pil_image = Image.open(io.BytesIO(tiff_data))
    return pil_image


def save_nsimage_as_png(ns_image, path: str):
    pil_obj = nsimage_to_pil(ns_image)
    pil_obj = pil_obj.resize((30, 30))
    with open(path, 'wb') as f:
        pil_obj.save(f, 'PNG', icc_profile=ImageCms.ImageCmsProfile(pillow_profile).tobytes())


def save_app_icon_in_app_icons_dir(icon_full_path: str,
                                   extension: str,
                                   tmp_directory_path: str = None,
                                   delete_tmp_dir_after_completion: bool = False):
    logger.info("save_app_icon_in_app_icons_dir")
    if os.path.exists(icon_full_path):
        img = icnsutil.IcnsFile(icon_full_path)

        if tmp_directory_path is None:
            tmp_dir_path = os.path.join(ICONS_DIR, "tmp_123fadslfidasylkufydsak")
        else:
            tmp_dir_path = tmp_directory_path

        if not os.path.exists(tmp_dir_path):
            os.makedirs(tmp_dir_path)
        else:
            empty_folder(tmp_dir_path)

        img.export(tmp_dir_path, allowed_ext='png', recursive=True, convert_png=True)

        # In case of several icons under the same icns file:
        all_file_versions = [{'filename': f, 'size': get_path_size(os.path.join(tmp_dir_path, f))}
                             for f in get_all_item_names_in_directory(tmp_dir_path)]
        file_ver_df = pd.DataFrame(all_file_versions)
        file_ver_df['is_optimal_size'] = (file_ver_df['size'] > 800) & (file_ver_df['size'] < 2000)
        if file_ver_df['is_optimal_size'].sum() > 0:
            selected_file_version = file_ver_df[file_ver_df['is_optimal_size']].iloc[0, 0]
        else:
            selected_file_version = file_ver_df[file_ver_df['size'] == file_ver_df['size'].min()].\
                iloc[0, 0]

        shutil.copyfile(os.path.join(tmp_dir_path, selected_file_version),
                        os.path.join(ICONS_DIR, extension+'.png'))

    if delete_tmp_dir_after_completion and os.path.exists(tmp_dir_path):
        delete_item(tmp_dir_path)


def turn_extensions_and_icons_from_CFBundleTypeExtensions_to_df(extensions_and_icons_list):
    extensions_and_icons_flattened = []
    for x in extensions_and_icons_list:
        if isinstance(x, tuple):
            if len(x) == 2:
                if len(x[0]) >= 2:
                    extensions_and_icons_flattened = \
                        extensions_and_icons_flattened + [(y, x[1]) for y in x[0]]
                elif len(x[0]) == 1:
                    extensions_and_icons_flattened.append((x[0][0], x[1]))
        elif isinstance(x, list):
            extensions_and_icons_flattened = (extensions_and_icons_flattened +
                                              [(y, None) for y in x])
    # Named columns rather than assigning to .columns afterwards: an app whose document
    # types declare no extensions at all flattens to nothing, and naming the columns of a
    # zero-column frame raises - which would abort the whole installation scan.
    return pd.DataFrame(extensions_and_icons_flattened, columns=['extension', 'icon'])


def get_app_level_icon_path(app_path_name: str):
    """
    The icon of the app itself, for extensions whose document type names no icon of its
    own. Returns None if the app names no icon, or names one that isn't on disk - the
    name in Info.plist is not proof the file was shipped.
    """
    icon_path = read_CFBundleIconFile(app_path_name)
    if icon_path is not None and os.path.exists(icon_path):
        return icon_path

    app_name = app_path_name.split(os.sep)[-1].replace('.app', '').replace(' ', '')
    try:
        files_in_app_folder = \
            get_all_items_in_path(os.path.join(app_path_name, 'Contents/Resources'), search_type=1)
    except:
        return None
    icon_files = [x for x in files_in_app_folder if x[-5:] == '.icns']
    app_icon_file = [x for x in icon_files
                     if x[:-5].lower() == app_name.lower() or x[:-5].lower() == 'appicon']
    if len(app_icon_file) > 0:
        return os.path.join(app_path_name, 'Contents', 'Resources', app_icon_file[0])
    return None


def get_app_supported_extensions_and_icons(app_path_name):
    extensions_and_icons = read_extensions_and_icons_from_CFBundleTypeExtensions(app_path_name)
    df = turn_extensions_and_icons_from_CFBundleTypeExtensions_to_df(extensions_and_icons)
    app_icon_path = get_app_level_icon_path(app_path_name)
    if df.shape[0] > 0:
        # Created up front rather than by the partial .loc assignments below, which leave
        # the columns missing entirely when no document type names an icon.
        df['icon_full_path'] = None
        df['icon_full_path_exists'] = False
        icon_exists_ind = df[df['icon'].apply(lambda x: x is not None)].index
        df.loc[icon_exists_ind, 'icon_full_path'] = \
            (df.loc[icon_exists_ind, :].
             apply(lambda x: os.path.join(app_path_name, 'Contents', 'Resources', x['icon']),
                   axis=1))
        df.loc[icon_exists_ind, 'icon_full_path_exists'] = \
            df.loc[icon_exists_ind, 'icon_full_path'].apply(os.path.exists)
        df['app_path_name'] = app_path_name
        df['icon_full_path_exists'] = df['icon_full_path_exists'].fillna(False).astype(bool)

        # An extension whose document type names no icon (or names one that isn't there)
        # would otherwise be reported as having no icon at all, which drops it from the
        # mapping table during installation and leaves it with the generic file icon in
        # the file explorer. The app's own icon stands in for it. LibreOffice is the case
        # that made this matter: it lists the extensions it opens without an icon for any
        # of them, so every extension it is the default app for lost its icon.
        if app_icon_path is not None:
            rows_without_an_icon = ~df['icon_full_path_exists']
            df.loc[rows_without_an_icon, 'icon'] = os.path.basename(app_icon_path)
            df.loc[rows_without_an_icon, 'icon_full_path'] = app_icon_path
            df.loc[rows_without_an_icon, 'icon_full_path_exists'] = True
        return df

    if app_icon_path is not None:
        return pd.DataFrame(
                            {'extension': np.nan,
                             'icon': os.path.basename(app_icon_path),
                             'icon_full_path': app_icon_path,
                             'icon_full_path_exists': True,
                             'app_path_name': app_path_name}, index=[0])

    return pd.DataFrame(columns=['extension', 'icon', 'icon_full_path', 'icon_full_path_exists',
                                 'app_path_name'])


"""
Copying, moving, deleting, creating
"""


def move_item_from_dir1_to_dir2(item: str, dir1: str, dir2: str):
    if os.path.exists(os.path.join(dir1, item)) and os.path.exists(dir2):
        try:
            shutil.move(os.path.join(dir1, item),
                        os.path.join(dir2, item))
            return 1
        except:
            return -1
    else:
        return -1


def delete_item(path: str):
    """ param <path> could either be relative or absolute. """
    if os.path.isfile(path) or os.path.islink(path):
        try:
            if os.path.exists(path):
                os.remove(path)  # remove the file
            success = 1
        except:
            success = -1
    elif os.path.isdir(path):
        try:
            if os.path.exists(path):
                shutil.rmtree(path)  # remove dir and all contains
            success = 1
        except:
            success = -1
    else:
        raise ValueError("file {} is not a file or dir.".format(path))
        success = -1
    return success


def empty_folder(path_to_empty: str):
    files = get_all_item_names_in_directory(path_to_empty)
    for f in files:
        os.remove(os.path.join(path_to_empty, f))


def copy_all_files_from_to(source_dir: str, target_dir: str, override: bool = True):
    if not os.path.exists(source_dir):
        return -1

    # Create the target directory if it doesn't exist
    os.makedirs(target_dir, exist_ok=True)
    success = 1
    # Copy each file from the source to the target directory
    for file_name in os.listdir(source_dir):
        full_file_path = os.path.join(source_dir, file_name)

        target_item_path = os.path.join(target_dir, file_name)
        if os.path.exists(target_item_path):
            if override:
                try:
                    os.remove(target_item_path)
                except:
                    return -1
            else:
                continue

        # Only copy files (skip subdirectories)
        if os.path.isfile(full_file_path):
            try:
                shutil.copy(full_file_path, target_dir)
            except:
                return -1

    return success


def copy_item_to_dir(item_full_path: str, dest_dir: str, override: bool = True):
    if os.path.exists(item_full_path) and os.path.exists(dest_dir):
        item_name = extract_filename_from_path(item_full_path)
        if not override and os.path.exists(os.path.join(dest_dir, item_name)):
            return 0
        try:
            if os.path.isdir(item_full_path):
                shutil.copytree(item_full_path, os.path.join(dest_dir, item_name))
            else:
                shutil.copy(item_full_path, os.path.join(dest_dir, item_name))
            return 1
        except:
            return -1
    else:
        return -1


def copy_item(item_full_path: str, dest_item_full_path: str):
    if item_full_path == dest_item_full_path:
        return 0
    if os.path.exists(item_full_path):
        try:
            if os.path.isdir(item_full_path):
                shutil.copytree(item_full_path, dest_item_full_path)
            else:
                shutil.copy(item_full_path, dest_item_full_path)
            return 1
        except:
            return -1
    else:
        return -1


def count_tree(src: str, should_stop: Callable[[], bool] = None) -> tuple[int, int]:
    """
    Counts the files under <src> and their total size in bytes, so a copy can report progress
    against a known total. Recurses with os.scandir and never follows directory symlinks.
    Returns (num_files, total_bytes). Unreadable entries are skipped rather than raising - the
    total is only used to drive a progress bar.

    should_stop() - polled while walking; returning True ends the walk early and returns the
    partial counts. Without it, counting a big folder on a slow volume (a network share, or a
    Cryptomator vault, where every entry is a round trip) is one uninterruptible job, and a paste
    cancelled during it only stops once the whole walk is done - minutes later.
    """
    num_files = 0
    total_bytes = 0

    def _stop() -> bool:
        return should_stop is not None and should_stop()

    if not os.path.isdir(src) or os.path.islink(src):
        try:
            return 1, os.lstat(src).st_size
        except OSError:
            return 1, 0

    dirs_to_visit = [src]
    while dirs_to_visit:
        if _stop():
            break
        current_dir = dirs_to_visit.pop()
        try:
            with os.scandir(current_dir) as entries:
                for entry in entries:
                    # Listing one directory is the longest step that cannot be interrupted, so
                    # this is as responsive as the walk can be made
                    if _stop():
                        return num_files, total_bytes
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            dirs_to_visit.append(entry.path)
                        else:
                            num_files += 1
                            total_bytes += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return num_files, total_bytes


def copy_tree_with_progress(src: str,
                            dest: str,
                            should_stop: Callable[[], bool] = None,
                            on_file_done: Callable[[int], None] = None) -> int:
    """
    Copies <src> to <dest> one file at a time, so the copy can be stopped part-way and can report
    progress. This is what the pasting thread uses instead of shutil.copytree, which is neither
    interruptible nor observable.

    should_stop()   - polled before every file; returning True aborts the copy
    on_file_done(n) - called after each file with the bytes just copied

    Returns 1 copied, 0 nothing to do, -1 error, -2 aborted. On abort the partially written
    destination is removed, so a cancelled paste doesn't leave half a folder behind.
    """
    if src == dest:
        return 0
    if not os.path.exists(src):
        return -1

    def _stop() -> bool:
        return should_stop is not None and should_stop()

    def _file_done(num_bytes: int):
        if on_file_done is not None:
            on_file_done(num_bytes)

    # A plain file (or a symlink to one) is a single copy, no walking needed
    if not os.path.isdir(src) or os.path.islink(src):
        if _stop():
            return -2
        try:
            shutil.copy2(src, dest, follow_symlinks=False)
            _file_done(os.path.getsize(dest) if os.path.exists(dest) else 0)
            return 1
        except Exception:
            logger.exception(f"copy_tree_with_progress failed to copy file {src} -> {dest}")
            return -1

    aborted = False
    failed = False
    # (source dir, destination dir) pairs still to walk
    dirs_to_visit = [(src, dest)]
    # Every directory pair created, so their metadata can be copied once their contents are in
    # place - writing into a directory bumps its mtime, so copystat has to come after, not before
    dirs_created = []
    try:
        os.makedirs(dest, exist_ok=True)
    except Exception:
        logger.exception(f"copy_tree_with_progress could not create {dest}")
        return -1

    while dirs_to_visit and not aborted:
        current_src, current_dest = dirs_to_visit.pop()
        try:
            entries = list(os.scandir(current_src))
        except OSError:
            logger.exception(f"copy_tree_with_progress could not read {current_src}")
            failed = True
            continue

        for entry in entries:
            if _stop():
                aborted = True
                break
            entry_dest = os.path.join(current_dest, entry.name)
            try:
                if entry.is_dir(follow_symlinks=False):
                    os.makedirs(entry_dest, exist_ok=True)
                    dirs_to_visit.append((entry.path, entry_dest))
                    dirs_created.append((entry.path, entry_dest))
                else:
                    shutil.copy2(entry.path, entry_dest, follow_symlinks=False)
                    _file_done(entry.stat(follow_symlinks=False).st_size)
            except Exception:
                logger.exception(f"copy_tree_with_progress failed on {entry.path}")
                failed = True

    if aborted:
        # Only ever removes the destination this call created
        try:
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
        except Exception:
            logger.exception(f"copy_tree_with_progress could not clean up aborted {dest}")
        return -2

    if failed:
        return -1

    # Directory metadata is copied last, once contents are in place (deepest first)
    for dir_src, dir_dest in reversed(dirs_created + [(src, dest)]):
        try:
            shutil.copystat(dir_src, dir_dest)
        except Exception:
            pass
    return 1


def copy_and_paste_item(item_full_path: str,
                        dest_item_full_path: str = None,
                        dest_path_excluding_filename: str = None):

    if dest_item_full_path is None and dest_path_excluding_filename is None:
        raise ValueError("Both dest_item_full_path and dest_path_excluding_filename are None.")
        return

    if dest_item_full_path is not None:
        if item_full_path == dest_item_full_path:
            return 0
        return copy_item(item_full_path, dest_item_full_path)
    else:
        return copy_item_to_dir(item_full_path, dest_path_excluding_filename)


def get_clipboard_copied_files_paths():
    logger.info(f"get_clipboard_copied_files_paths")
    clipboard = QApplication.clipboard()
    copied_file_paths = []
    if clipboard.mimeData().hasUrls():
        # toLocalFile(), not toString() with the 'file://' prefix cut off: toString() escapes
        # the characters a URL cannot carry literally, so a file named "a | b.png" came back as
        # "a %7C b.png" (and "#" as "%23"). That path does not exist, and the paste then quietly
        # copied nothing. toLocalFile() hands back the real path, unescaped.
        # Anything that is not a local file (an http:// link, say) yields '' and is dropped.
        copied_file_paths = [path for path in
                             (url.toLocalFile() for url in clipboard.mimeData().urls())
                             if path != '']
    return copied_file_paths


# move_to_trash outcomes
TRASH_OK = 1
TRASH_ITEM_MISSING = -1
TRASH_UNAVAILABLE = 0


def volume_of_path(path: str) -> str:
    """The mount point the path lives on - '/Volumes/Tech' for '/Volumes/Tech/a/b', '/' for
    anything on the boot disk. Used to name the volume in messages about it."""
    path = os.path.abspath(path)
    while path != os.path.dirname(path):
        if os.path.ismount(path):
            return path
        path = os.path.dirname(path)
    return path


def move_to_trash(item_path: str):
    """Move an item to the Trash.

    Returns TRASH_OK on success, TRASH_ITEM_MISSING if the path is already gone, and
    TRASH_UNAVAILABLE when the volume holding the item has no Trash at all: network shares
    (SMB/AFP), FAT/exFAT drives and volumes with the Trash turned off have no .Trashes
    folder, and macOS answers NSFileManager.trashItemAtURL: with "The volume doesn't have a
    trash." send2trash raises that as an OSError. Letting it escape broke whatever was doing
    the deleting - undoing a paste showed the raw error and corrupted the undo stack, and
    DeletionThread's worker died mid-loop with nothing deleted and no message - so it is
    reported through the return value and left to the caller to tell the user about.
    """
    if not os.path.exists(item_path):
        return TRASH_ITEM_MISSING
    try:
        send2trash(item_path)
    except OSError as e:
        logger.warning(f"move_to_trash: '{volume_of_path(item_path)}' has no Trash "
                       f"({e}); '{item_path}' was left alone")
        return TRASH_UNAVAILABLE
    return TRASH_OK


# move_item outcome, on top of copy_tree_with_progress's 1 / 0 / -1 / -2: the item was copied to
# another volume but the original could not be deleted, so it now exists in both places
MOVE_SOURCE_NOT_REMOVED = 2


def is_same_volume(src: str, dest_dir: str) -> bool:
    """True when <src> and the folder <dest_dir> are on the same volume, i.e. moving between them
    is a rename rather than a copy. Only a hint - move_item finds out for itself either way."""
    try:
        return os.lstat(src).st_dev == os.stat(dest_dir).st_dev
    except OSError:
        return False


def move_item(src: str,
              dest: str,
              should_stop: Callable[[], bool] = None,
              on_file_done: Callable[[int], None] = None) -> int:
    """
    Moves <src> to <dest> the way Finder does: a rename when both are on the same volume, which is
    instant however big the item is. Only when the rename is refused because <dest> is on another
    volume (EXDEV) is the item copied with copy_tree_with_progress, and the original then deleted
    permanently - but only after the copy fully succeeded.

    <dest> must not exist: conflicts are resolved by the caller, and os.rename would otherwise
    silently overwrite a file sitting there.

    Returns 1 moved, 0 nothing to do, -1 error (source untouched), -2 aborted during a cross-volume
    copy (source untouched, partial copy removed), MOVE_SOURCE_NOT_REMOVED copied but the
    original could not be deleted.
    """
    if src == dest:
        return 0
    if not os.path.lexists(src):
        return -1
    if os.path.lexists(dest):
        logger.error(f"move_item: destination {dest} already exists")
        return -1

    try:
        os.rename(src, dest)
    except OSError as e:
        if e.errno != errno.EXDEV:
            # e.g. EINVAL when moving a folder into its own subfolder
            logger.exception(f"move_item failed to move {src} -> {dest}")
            return -1
    else:
        if on_file_done is not None:
            on_file_done(0)
        return 1

    # Different volume: copy, then remove the original
    result = copy_tree_with_progress(src, dest, should_stop=should_stop, on_file_done=on_file_done)
    if result != 1:
        return result
    try:
        removed = delete_item(src)
    except Exception:
        removed = -1
    if removed != 1:
        logger.error(f"move_item copied {src} -> {dest} but could not delete the original")
        return MOVE_SOURCE_NOT_REMOVED
    return 1


def create_file(full_file_path: str):
    try:
        open(full_file_path, 'a').close()
        return 1
    except:
        return -1



"""
Misc
"""


def dir_(obj, substring: str = '') -> pd.DataFrame:
    returned_values = [x for x in dir(obj) if substring in x]
    return pd.DataFrame(columns=returned_values).columns.values


def get_all_item_names_in_directory(directory_path: str) -> pd.DataFrame:
    p = Path(directory_path)
    files_in_directory = []
    for x in p.iterdir():
        files_in_directory.append(x.name)
    return files_in_directory


def get_all_app_names_in_path(path: str) -> list[str]:
    all_app_names = get_all_items_in_path(path, search_type=2)
    return [os.path.join(path, i) for i in all_app_names if i[-4:] == '.app']


def rename_file_or_dir(path_to_file_or_dir: str, new_name: str):
    new_path = os.path.join(os.sep.join(path_to_file_or_dir.split(os.sep)[:-1]), new_name)
    os.rename(path_to_file_or_dir, new_path)


def get_dataframe_of_file_names_in_directory(directory_path: str) -> pd.DataFrame:
    if not os.path.exists(directory_path):
        return pd.DataFrame({conf.FILE_EXPLORER_FILENAME_COL_NAME: [],
                             'Date modified': [],
                             'Size': [],
                             'Type': [],
                             'file_type': [],
                             'size_raw': [],
                             'extension_n_char': [],
                             'date_modified_raw': [],
                             'is_folder': [],
                             'is_hidden': [],
                             })
    file_name = []
    date_modified = []
    date_modified_raw = []
    size_string = []
    size_raw = []
    types = []
    type_icons = []
    extension_n_char = []
    is_folder_ = []
    is_hidden_ = []
    date_format = conf.DATE_FORMAT
    # One scandir pass reusing a single stat() per item. This runs on the UI thread for every
    # refresh of every visible pane, so the per-item cost here is what a folder change costs.
    try:
        entries = list(os.scandir(directory_path))
    except OSError:
        entries = []
    for x in entries:
        new_path = x.path
        try:
            stat_result = x.stat()
            is_dir_ = x.is_dir()
            size_ = stat_result.st_size
            mtime_ = stat_result.st_mtime
            type_ = get_file_type_cached(new_path, is_dir_)
            extension_ = '' if is_dir_ else extract_extension_from_name(x.name)

            is_folder_.append(is_dir_)
            file_name.append(x.name)
            date_modified.append(
                datetime.datetime.fromtimestamp(mtime_).strftime(date_format))
            types.append(type_)
            if type_ == 'Folder':
                size_string.append("--")
            else:
                size_string.append(size_bytes_to_string(size_))
            type_icons.append(get_type_as_icon_string(new_path, is_dir=is_dir_,
                                                      extension=extension_))
            extension_n_char.append(len(extension_))
            size_raw.append(size_)
            date_modified_raw.append(mtime_)
            is_hidden_.append(is_hidden_from_stat(x.name, stat_result))
        except Exception:
            # Entries that vanish or can't be read mid-listing are dropped, as before - but say so
            logger.debug(f"get_dataframe_of_file_names_in_directory skipped {new_path}",
                         exc_info=True)
    df = pd.DataFrame({conf.FILE_EXPLORER_FILENAME_COL_NAME: file_name,
                       'Date modified': date_modified,
                       'Size': size_string,
                       'Type': types,
                       'file_type': type_icons,
                       'size_raw': size_raw,
                       'extension_n_char': extension_n_char,
                       'date_modified_raw': date_modified_raw,
                       'is_folder': is_folder_,
                       'is_hidden': is_hidden_,
                       })
    if conf.SHOW_HIDDEN_ITEMS or df.shape[0] == 0:
        return df
    else:
        return df[[not i for i in is_hidden_]]


def get_all_items_in_path(path: str, search_type: int = 0, extension: str = None):
    """
    search_type==0: all
    search_type==1: files only
    search_type==2: folders only
    """
    all_items = []
    if os.path.exists(path):
        all_items = [f for f in listdir(path)]
    if search_type == 1:
        all_items = [f for f in all_items if isfile(join(path, f))]
        if extension is not None:
            all_items = [f for f in all_items if f.endswith(extension)]
    if search_type == 2:
        all_items = [f for f in all_items if not isfile(join(path, f))]
    return all_items


def run_file_in_terminal(item_path: str, app_name: str = None):
    if app_name is None:
        # Honor a previously-chosen "default app for this file type" (if any).
        app_name = extensions_to_icons_mapper.get_default_app_for_extension(
            extract_extension_from_path(item_path))
    if chr(92) in item_path:
        item_path = item_path.replace(" ", chr(92) + " ")
    logger.info(f"run_file_in_terminal {item_path}, {app_name}")
    try:
        if app_name is None:
            success = os.system(f"open '{item_path}'")
        else:
            success = os.system(f"open -a '{app_name}' '{item_path}'")
        return success
    except:
        return -1


def _is_apple_terminal(app_path: str) -> bool:
    """True when app_path is (or names) macOS's own Terminal.app."""
    if not app_path:
        return True
    return os.path.basename(os.path.normpath(app_path)) in ('Terminal', 'Terminal.app')


def _resolve_terminal_app(terminal_app: str = None) -> str:
    """The terminal app to use: the given one, else the configured one. '' means Terminal."""
    if terminal_app is None:
        terminal_app = conf.DEFAULT_TERMINAL_APP
    terminal_app = os.path.expanduser(str(terminal_app or '').strip())

    # A configured app path that no longer exists (app deleted, typo in the config dialog)
    # falls back to Terminal rather than doing nothing.
    if os.sep in terminal_app and not os.path.exists(terminal_app):
        logger.warning(f"Default terminal app '{terminal_app}' not found - using Terminal")
        terminal_app = ''
    return terminal_app


def write_temporary_script(script: str, suffix: str = '') -> str:
    """Writes the script into an executable temporary file, which the caller has to delete."""
    fd, script_path = tempfile.mkstemp(prefix='cleanfinder_', suffix=suffix)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(script)
    os.chmod(script_path, 0o700)
    return script_path


def run_script_in_terminal(script: str, terminal_app: str = None):
    """
    Runs a shell script in a new window of the terminal app (see open_path_in_terminal).

    The script goes into a temporary executable .command file, the extension macOS terminals
    run when asked to open it. It is not deleted here, because the terminal reads it only after
    `open` has returned: the script should delete itself (`rm -- "$0"`).
    """
    terminal_app = _resolve_terminal_app(terminal_app) or 'Terminal'
    script_path = write_temporary_script(script, suffix='.command')
    logger.info(f"run_script_in_terminal {script_path} with {terminal_app}")
    try:
        subprocess.run(["open", "-a", terminal_app, script_path], check=True)
    except (OSError, subprocess.CalledProcessError):
        os.remove(script_path)
        raise


def open_path_in_terminal(item_path: str, terminal_app: str = None):
    """
    Opens a terminal at the specified path.
    If the path is a file, it opens the terminal in the file's parent directory.

    terminal_app is the app to use (a path like /Applications/iTerm.app, or an app name);
    when omitted it is the "Default terminal app" setting (conf.DEFAULT_TERMINAL_APP).
    macOS's Terminal keeps the AppleScript route (a new window that has already run `cd`);
    any other app gets the folder through `open -a <app> <folder>`, which iTerm, Warp,
    Ghostty etc. answer by opening a new window in that folder.
    """
    # 1. Expand paths like '~' and get the absolute path
    abs_path = os.path.abspath(os.path.expanduser(item_path))

    # 2. If it's a file, get its containing directory
    if os.path.isfile(abs_path):
        target_dir = os.path.dirname(abs_path)
    elif os.path.isdir(abs_path):
        target_dir = abs_path
    else:
        raise FileNotFoundError(f"The path '{item_path}' does not exist.")

    terminal_app = _resolve_terminal_app(terminal_app)

    if not _is_apple_terminal(terminal_app):
        logger.info(f"open_path_in_terminal {target_dir} with {terminal_app}")
        subprocess.run(["open", "-a", terminal_app, target_dir], check=True)
        return

    # 3. Construct AppleScript to open Terminal and change directory
    # shlex.quote ensures spaces and special characters in the path are safely escaped
    escaped_path = shlex.quote(target_dir)

    applescript = f'''
    tell application "Terminal"
        do script "cd {escaped_path}"
        activate
    end tell
    '''

    # 4. Execute the AppleScript
    subprocess.run(["osascript", "-e", applescript], check=True)


def show_in_finder(item_path: str, selected_item_paths: list[str] = None):
    """
    Opens macOS Finder at the specified path.
    If the path is a file, its containing directory is opened.
    If selected_item_paths is given, those items are revealed and selected in Finder.
    """
    abs_path = os.path.abspath(os.path.expanduser(item_path))

    if os.path.isfile(abs_path):
        target_dir = os.path.dirname(abs_path)
    elif os.path.isdir(abs_path):
        target_dir = abs_path
    else:
        raise FileNotFoundError(f"The path '{item_path}' does not exist.")

    # Only keep items that actually exist on disk.
    item_paths = [os.path.abspath(os.path.expanduser(p)) for p in (selected_item_paths or [])]
    item_paths = [p for p in item_paths if os.path.exists(p)]

    if not item_paths:
        subprocess.run(["open", target_dir], check=True)
        return

    # Reveal (and thereby select) the items in Finder via AppleScript. Escape
    # backslashes and quotes so paths with special characters stay valid strings.
    def _escape(p: str) -> str:
        return p.replace("\\", "\\\\").replace('"', '\\"')

    file_refs = ", ".join(f'(POSIX file "{_escape(p)}")' for p in item_paths)
    applescript = f'''
    tell application "Finder"
        activate
        reveal {{{file_refs}}}
    end tell
    '''
    subprocess.run(["osascript", "-e", applescript], check=True)


def open_application(app_path: str) -> int:
    """
    Opens an application from the /Applications folder on macOS.

    :param app_name: The name of the application (e.g., 'Safari', 'TextEdit').
    """
    try:
        subprocess.run(["open", app_path], check=True)
        return 1
    except subprocess.CalledProcessError as e:
        return -1


# E.g, if path contains items named "New folder", "New folder 2" --> output "New folder 3"
def increment_max_item_name(all_item_names_in_path: list[str], path: str, item_name: str):
    filename_no_ext = remove_extension_from_filename(item_name)
    item_exension = extract_extension_from_path(item_name)
    exension_len = len(item_exension)
    filename_len = len(filename_no_ext)
    similar_filenames = \
        [remove_extension_from_filename(x)
         for x in all_item_names_in_path
         if extract_extension_from_path(x) == item_exension]
    similar_filenames = \
        [x for x in similar_filenames if x[:filename_len] == filename_no_ext]
    max_suffix = \
        get_max_integer_suffix_among_strings_with_prefix(similar_filenames, filename_no_ext)
    full_item_exension = '.' + item_exension if exension_len >= 1 else item_exension
    if max_suffix is None:
        if len(similar_filenames) == 0:
            return os.path.join(path, filename_no_ext + full_item_exension)
        else:
            return os.path.join(path, filename_no_ext + " 2" + full_item_exension)
    else:
        return os.path.join(path, filename_no_ext + " " + str(max_suffix+1) + full_item_exension)

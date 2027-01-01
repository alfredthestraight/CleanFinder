"""
Starts the installed CleanFinder.app when the user logs in (the START_AT_LOGIN option).

Done with a LaunchAgent: a small file in ~/Library/LaunchAgents that macOS reads at login. Writing
or deleting it takes effect at the next login, and does not start or stop anything now.
"""
import os
import plistlib
import sys

from src.shared.vars import logger

BUNDLE_ID = 'com.cleanfinder.app'
LABEL = BUNDLE_ID + '.login'
LAUNCH_AGENT_PATH = os.path.expanduser(f'~/Library/LaunchAgents/{LABEL}.plist')
# Passed to the app when it is started at login, so that it opens no window (see CleanFinder.py)
BACKGROUND_ARGUMENT = '--background'


def installed_app_path() -> str | None:
    """The CleanFinder.app this process runs from, or None if it is not an installed one: a run
    from the source code, or a build still in dist/, must not become what starts at login."""
    if not getattr(sys, 'frozen', False):
        return None
    # <app>/Contents/MacOS/CleanFinder
    app_path = os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(sys.executable))))
    applications_dirs = ('/Applications', os.path.expanduser('~/Applications'))
    if app_path.endswith('.app') and app_path.startswith(tuple(d + '/' for d in applications_dirs)):
        return app_path
    return None


def update_login_item(enabled: bool):
    """Make the LaunchAgent match the option. Does nothing unless run from the installed app."""
    app_path = installed_app_path()
    if app_path is None:
        return
    try:
        if not enabled:
            if os.path.exists(LAUNCH_AGENT_PATH):
                os.remove(LAUNCH_AGENT_PATH)
                logger.info(f'Start at login is off: deleted {LAUNCH_AGENT_PATH}')
            return
        content = plistlib.dumps({
            'Label': LABEL,
            # Through `open`, like a click in the Dock, so macOS treats it as the same app. -g
            # keeps it from coming to the front.
            'ProgramArguments': ['/usr/bin/open', '-g', app_path, '--args', BACKGROUND_ARGUMENT],
            'RunAtLoad': True,
            # Lets System Settings > Login Items show CleanFinder rather than "open"
            'AssociatedBundleIdentifiers': [BUNDLE_ID],
        })
        if os.path.exists(LAUNCH_AGENT_PATH):
            with open(LAUNCH_AGENT_PATH, 'rb') as f:
                if f.read() == content:
                    return
        os.makedirs(os.path.dirname(LAUNCH_AGENT_PATH), exist_ok=True)
        with open(LAUNCH_AGENT_PATH, 'wb') as f:
            f.write(content)
        logger.info(f'Start at login is on: wrote {LAUNCH_AGENT_PATH}')
    except OSError as e:
        logger.warning(f'Could not update {LAUNCH_AGENT_PATH}: {e}')

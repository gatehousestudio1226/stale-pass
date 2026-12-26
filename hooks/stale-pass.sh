#!/bin/bash
# Starts stale_pass.py for one hook event; hooks.json calls it as `bash -p`, so that no BASH_ENV file runs first.
# Whatever goes wrong here, Claude goes on: this script never ends with 2.
# -I -S: Python starts without PYTHONPATH, a sitecustomize.py or a .pth file, and doesn't look into the folder it is
# started in, so nothing that lies in the repository can take the place of its own modules. -X utf8: a file name may
# hold letters that the language setting of the shell doesn't have.
here="${BASH_SOURCE[0]%/*}"
payload=$(cat)
# Most commands have nothing to do with tests: spare them the start of Python.
if [ "$1" = command ] && [ -z "$STALE_PASS_TESTS" ]; then
  case "$payload" in
    *test* | *spec* | *e2e* | *check* | *verify* | *jest* | *mocha* | *jasmine* | *karma* | *phpunit* | *pest*) ;;
    *bats* | *tox* | *nox* | *nose2* | *behave* | *cucumber* | *busted* | *cypress* | *"npm t"* | *"npm tst"*) ;;
    *) exit 0 ;;
  esac
fi
printf '%s' "$payload" | python3 -I -S -B -X utf8 "$here/stale_pass.py" && exit 0
# python3 doesn't start here (asdf, an old pyenv, none at all): try the system's own.
printf '%s' "$payload" | /usr/bin/python3 -I -S -B -X utf8 "$here/stale_pass.py" && exit 0
[ "$1" = stop ] && echo "stale-pass did not run: no working python3 here. Claude was not held." >&2 && exit 1
exit 0

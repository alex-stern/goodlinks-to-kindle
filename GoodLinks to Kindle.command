#!/bin/sh
# Double-click in Finder to start the web app (see app.py). Keep the Terminal window open while using it.
cd "$(dirname "$0")" || exit 1
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"  # where op and epubcheck are installed
export PATH
/usr/bin/python3 app.py && exit
printf '\nThe app stopped because of a problem (see above). Press Return to close. '  # some terminals close at once
read -r _

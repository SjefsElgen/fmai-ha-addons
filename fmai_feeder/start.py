"""Prepare only our subdirectory before dropping all root privileges."""
import os
import sys
os.umask(0o077)
path='/data/feeder-assets'
try:
    os.mkdir(path,0o700)
except FileExistsError:
    pass
fd=os.open(path,os.O_DIRECTORY|os.O_NOFOLLOW)
os.fchown(fd,65534,65534)
os.fchmod(fd,0o700)
os.close(fd)
os.setgroups([])
os.setgid(65534)
os.setuid(65534)
os.execv(sys.executable,[sys.executable,'-B','server.py'])

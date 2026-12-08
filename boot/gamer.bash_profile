# tty1 is the autologin gamescope session. Other logins get a shell.
if [ "$(tty 2>/dev/null)" = "/dev/tty1" ]; then
	exec /usr/libexec/rp6-session-user
fi

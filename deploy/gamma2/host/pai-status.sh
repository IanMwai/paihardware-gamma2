# /etc/profile.d/pai-status.sh - installed by deploy/gamma2/host/setup-shared.sh
#
# At every interactive login, say whether a measurement or campaign is using
# the DAQ, and whether archive pushes are failing. Prints nothing when the DAQ
# is free and archiving is healthy. This reaches people who never use `pai`
# (a raw Python script on a measured GPU silently adds its power to the run),
# not only those who would see `pai hardware` refuse.
case $- in *i*) ;; *) return 0 2>/dev/null || exit 0 ;; esac
command -v pai >/dev/null 2>&1 || return 0 2>/dev/null || exit 0
# profile.d runs this before pai.sh (which exports PAI_STATE_DIR), so name it here.
PAI_STATE_DIR=${PAI_STATE_DIR:-/srv/pai/output/.pai} timeout 5 pai status --banner 2>/dev/null || true

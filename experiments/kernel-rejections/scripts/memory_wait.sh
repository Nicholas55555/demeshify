# Sourced by the run_*.sh scripts: wait until NEED_GB (default 6) GB of commit memory are free before a step.
# The coordinator's rule (2026-12-10): one engine job at a time, and none started below 6 GB of free commit memory.
NEED_GB="${NEED_GB:-6}"

free_commit_gb() {
    powershell -NoProfile -Command "[math]::Round((Get-CimInstance Win32_OperatingSystem).FreeVirtualMemory / 1MB, 1)" | tr -d '\r'
}

wait_for_memory() {              # every 30 s, for up to 4 hours, then stop the script (exit 2)
    local tries=0 free
    while true; do
        free="$(free_commit_gb)"
        if awk -v f="$free" -v n="$NEED_GB" 'BEGIN { exit !(f >= n) }'; then
            echo "free commit ${free} GB (need ${NEED_GB}) $(date +%H:%M:%S)"
            return 0
        fi
        tries=$((tries + 1))
        if [ "$tries" -gt 480 ]; then
            echo "free commit still ${free} GB after 4 hours (need ${NEED_GB}): stopping"
            exit 2
        fi
        [ $((tries % 20)) -eq 1 ] && echo "free commit ${free} GB, waiting for ${NEED_GB} $(date +%H:%M:%S)"
        sleep 30
    done
}

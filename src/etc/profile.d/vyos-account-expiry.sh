# Tell a temporary account (system login user <name> valid-until) when it ends
if [ -n "$PS1" ] && [ -n "$USER" ]; then
    _vyos_valid_until=$(cli-shell-api returnActiveValue system login user "$USER" valid-until 2>/dev/null)
    if [ -n "$_vyos_valid_until" ]; then
        echo "This is a temporary account: it expires at ${_vyos_valid_until/T/ } ($(date +%Z))."
    fi
    unset _vyos_valid_until
fi

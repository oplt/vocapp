# Android build and testing

Build commands are supported only in a properly provisioned environment:

```bash
uv run flet build apk --output build/apk
uv run flet build aab --output build/aab
```

Flet build prerequisites and exact package metadata must be confirmed in the
target environment. Signing inputs must come from secret stores and must not be
committed.

Manual device gates:

```text
- first launch and bundled content
- offline lesson and restart persistence
- interrupted and checksum-failed download
- upgrade from the previous APK
- Unicode rendering and small-screen layout
- account sign-in, export, deletion, and sign-out
- back navigation and orientation changes
```

No APK/AAB or real-device result is claimed until the command and device
test are actually completed.
## Completed verification

- Automated app, generator, backend, lint, content, sync, download, migration,
  and fake-provider tests can run in CI without secrets.
- Backend startup rejects insecure production JWT, SQLite, and wildcard CORS
  settings.
- App and generator runtime boundaries exclude provider/backend secrets.

## Manual release gates

- [ ] A real Android device or emulator has completed offline, restart, upgrade,
  Unicode, and interrupted-download tests.
- [ ] Every released pack has source licensing and human review evidence.
- [ ] Privacy disclosures reflect account, sync, and optional generation data.
- [ ] Account export and deletion were exercised against the production schema.
- [ ] Signing certificates and store keys are available through controlled access.
- [ ] Dependency, vulnerability, and license reviews are approved.
- [ ] Monitoring alerts, backup restore, rollback, and incident contacts are tested.
- [ ] App-store assets, package names, version codes, and submission forms are complete.

## Production blockers

Do not mark the product production-ready until real-device testing, human content
review, signing credentials, privacy review, and a successful restore test are
recorded. No deployment or store publication has occurred.
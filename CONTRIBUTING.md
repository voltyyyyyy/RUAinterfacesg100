# Contributing

Start a topic branch from `main`. Submit it as a pull request with the new behavior, how to reproduce it, and which adapter or simulator you used. For API changes include the JSON request and response in the adapter guide.

## What to include

- Make hardware features optional. Add an example in memory and a test for an adapter without the feature.
- Keep units, joint numbering and coordinate frames explicit. Document how missing feedback is represented.
- Run the Python and browser checks in the [README](README.md).
- Use generated camera images for examples. Leave credentials, recordings, device identifiers and deployment paths out of commits, screenshots and bug reports.

## Releases

`main` is the integration branch. Tagged versions use `vMAJOR.MINOR.PATCH`. Use a major release for incompatible adapter or HTTP changes, a minor release for backward-compatible additions and a patch release for fixes. Check the test suite and update [the changelog](CHANGELOG.md) before tagging a release.

# Contributing to XACIONA

Thank you for your interest in improving XACIONA. This document explains the contribution process and the terms that apply when you submit code, documentation, tests, bug reports, or other material to the project.

XACIONA is source-available proprietary software. Permission to inspect the repository does not grant permission to publish a competing distribution, sell the software, or offer it as a public hosted service. See [`LICENSE.md`](LICENSE.md) before contributing.

## 1. Ways to contribute

Contributions may include:

- Bug reports with clear reproduction steps.
- Security reports submitted privately under [`SECURITY.md`](SECURITY.md).
- Fixes for confirmed bugs.
- Tests that demonstrate expected behavior or prevent regressions.
- Documentation corrections and improvements.
- Accessibility, performance, and usability improvements.

For significant changes, open an issue or discussion first so the design can be reviewed before substantial implementation work begins. Do not put sensitive vulnerability details in a public issue or pull request.

## 2. Before submitting a change

1. Check existing issues and documentation to avoid duplicating work.
2. Keep changes focused and explain the user-visible or security impact.
3. Add or update automated tests for behavior changes where practical.
4. Do not include passwords, session tokens, TOTP secrets, private keys, real user data, database files, uploaded files, or production logs.
5. Do not add dependencies without explaining why they are needed and identifying their licenses.
6. Preserve existing compatibility and data unless a migration is explicitly part of the change.
7. Run the applicable checks before opening a pull request.

Typical checks from the repository root are:

```sh
python -m compileall -q app tests
python -m pytest tests/ -q
```

When Node.js is installed, validate the browser scripts as well:

```sh
for file in app/static/*.js; do node --check "$file"; done
```

If a check cannot be run, say so in the pull request and explain why. Do not claim that a test passed unless it was actually run.

The GitHub Actions workflow in [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs the SQLite-backed pytest suite on Ubuntu and Windows with Python 3.13 and 3.14, checks browser JavaScript syntax, validates the Docker Compose configuration, and builds the PostgreSQL-first image. JUnit and coverage reports are uploaded as workflow artifacts. Public CI does not connect to PostgreSQL staging/production, resolve operator DPAPI credentials, run PG-9 operational acceptance, publish images, or deploy servers. Those checks require a separately controlled operator environment. Repository administrators should configure a branch ruleset for `main` that requires the Python tests, frontend syntax, and container-build checks before merging; adding a workflow does not enable branch protection by itself.

## 3. Pull request expectations

A pull request should include:

- A concise description of the problem and proposed solution.
- The affected application areas and files.
- Any database migration or configuration impact.
- Security and privacy implications, especially for authentication, sessions, uploads, messages, and administrator actions.
- Tests added or run, including their actual results.
- Screenshots or a short recording for visible interface changes, without exposing personal data.

Keep formatting consistent with the surrounding code. Avoid unrelated refactoring in a focused bug-fix pull request. The Licensor may request changes, decline a contribution, or close a pull request without merging it.

## 4. Contributor rights and license grant

You retain ownership of the original material that You contribute, subject to any rights held by other authors or rightsholders. By submitting a contribution for inclusion in XACIONA, You grant the Licensor a **worldwide, perpetual, irrevocable, non-exclusive, royalty-free, fully paid-up, transferable, and sublicensable license** to use, reproduce, modify, prepare derivative works from, publicly display, publicly perform, distribute, make available, and otherwise exploit that contribution, in source or object form, as part of XACIONA or in connection with the project, under the proprietary license or other license terms selected by the Licensor.

To the extent that You own or control patent claims necessarily infringed by the contribution alone or by its combination with the version of XACIONA to which it is submitted, You also grant the Licensor a worldwide, perpetual, irrevocable, non-exclusive, royalty-free, fully paid-up, transferable, and sublicensable patent license to make, have made, use, offer to sell, sell, import, and otherwise transfer the contribution and such combinations.

This grant does **not** transfer ownership of Your contribution to the Licensor. Any transfer of ownership must be set out in a separate written assignment signed by the relevant parties.

## 5. Contributor representations

When submitting a contribution, You represent that:

1. You are legally entitled to submit it and grant the rights described above.
2. The contribution is Your original work or You have identified its source and have authority to submit it under compatible terms.
3. To the best of Your knowledge, the contribution does not knowingly infringe another person's intellectual-property, privacy, or other rights.
4. You have disclosed material third-party code, assets, generated content, or other dependencies included in the contribution and their applicable license terms.
5. You have not included confidential information, credentials, personal data, or material that You are not authorized to disclose.

Do not submit code copied from a project whose license or terms are incompatible with the XACIONA project unless the Licensor has reviewed and approved the provenance and licensing in writing.

## 6. Explicit acceptance

Before a first contribution is merged, the contributor must include the following statement in the pull request description or a pull request comment:

> I have read `LICENSE.md` and `CONTRIBUTING.md`. I agree to the contributor rights grant and representations in Sections 4 and 5 of `CONTRIBUTING.md`, and I confirm that I am authorized to submit this contribution.

Do not post private identity documents or sensitive personal information in a public pull request. The Licensor may request reasonable private confirmation of identity or authority where needed to resolve ownership or licensing questions.

The Licensor may require a separate signed contributor agreement for substantial contributions, employment-related contributions, contributions made on behalf of an organization, or contributions where ownership or authority is unclear.

## 7. Third-party code and assets

Every third-party library, code fragment, font, image, icon, or other asset must be identified before it is added. Include its name, source, version (where applicable), copyright notice, and license. Do not assume that publicly accessible material is free to copy or redistribute.

Runtime dependencies are listed in `requirements.txt`; development dependencies are listed in `requirements-dev.txt`. Their licenses remain separate from the XACIONA license.

## 8. Security-related contributions

Do not publish an exploitable vulnerability in an issue or pull request. Send a private report using the instructions in [`SECURITY.md`](SECURITY.md). Security fixes should avoid exposing exploit details before a fix or mitigation is available.

## 9. Review and acceptance

Submitting a patch does not guarantee acceptance or merging. The Licensor controls the official repository and may edit, rework, defer, reject, or remove a proposed contribution. If accepted, a contribution may be modified and distributed as part of XACIONA under terms selected by the Licensor, subject to the rights granted in this document and any applicable third-party terms.

## 10. Contact

For contribution and licensing questions, contact:

**Darshseraphic (Darshan)**  
[Darsh.seraphic@gmail.com](mailto:Darsh.seraphic@gmail.com)

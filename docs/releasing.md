# Releasing

Publishing a GitHub release runs `.github/workflows/release.yml`, which tests, builds and uploads to PyPI. No token is stored: PyPI trusts the workflow file.

## Once, before the first release

Only the owner can do these steps.

1. **Make the repository public** under Settings > General > Danger Zone. The README links to it, and people need to see what they install. Look through the files and the commit history first, because all of it becomes visible.
2. **Register the project on PyPI.** Sign in at <https://pypi.org/manage/account/publishing/> and add a *pending publisher* for GitHub, which works before the project exists:

   | Field | Value |
   |---|---|
   | PyPI project name | `agent-efficiency-inspector` |
   | Owner | `manojkamedi` |
   | Repository name | `agent-efficiency-inspector` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher does not reserve the name. Release soon after.
3. **Create the environment** `pypi` under Settings > Environments. Adding yourself as a required reviewer gives you a last chance to stop an upload.

## Every release

1. Set the version in `pyproject.toml` and in `src/agent_efficiency_inspector/__init__.py` if it is repeated there, and update `CHANGELOG.md`.
2. For the first release, change the Install section of the README to `pip install agent-efficiency-inspector`. PyPI shows the README as its project page. Do the same in the Install section of `skill/SKILL.md`.
3. Wait until CI on `main` is green.
4. Create a GitHub release with the tag `v<version>`, for example `v0.1.0`.
5. Check it in a new environment: `pip install agent-efficiency-inspector && agent-efficiency-inspector --version`.

A version can never be uploaded twice. If one is broken, *yank* it on PyPI and release the next.

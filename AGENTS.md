# Repository Guidelines

At the start of a new session, read [`docs/HANDOFF.md`](docs/HANDOFF.md) first: it records the current stage, verified checks, next steps and safety boundaries.

## Project Structure

This repository contains the RAGFlow KSP stand (Windows daily workflow, Linux bootstrap/UI, OpenCode V2 adapter/diagnostics and documentation). Put related modules together and document the actual source, test, and asset paths in the README. Keep fixtures near the tests that use them. Use paths relative to the repository root in examples so contributors can run them from their own checkout.

## Build, Test, and Development

When you introduce a build or runtime, add the prerequisites and exact setup, run, build, and test commands to the README. State which directory to run each command from and where generated output goes. Include a short example that lets a contributor verify a clean setup.

## Coding Style and Naming

Follow the conventions of the language and nearby code for indentation, filenames, and symbols. Use descriptive names that reflect what each module or function does. If you add a formatter or linter, check in its configuration and document the command used to run it.

## Testing

When adding a test framework, document how to run the full suite and a single test file. Name tests for the behavior they check. For bug fixes, add a regression test when practical. If a change needs manual verification, include the steps and expected result in the pull request.

## Commits and Pull Requests

Use short commit subjects that describe the change, such as `Document local setup`. In a pull request, summarize the change and its purpose, list the checks you ran, and link a relevant issue when one exists. Include screenshots for visual changes when they help reviewers verify the result.

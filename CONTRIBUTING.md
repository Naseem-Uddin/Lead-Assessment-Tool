# Contributing

Thank you for your interest in contributing! This is a portfolio project, but pull requests that improve robustness, add tests, or extend scoring logic are welcome.

## Getting started

1. Fork the repository and clone your fork.
2. Follow the setup steps in [README.md](README.md) to run the project locally.
3. Create a feature branch from `main`:
   ```bash
   git checkout -b feature/your-feature-name
   ```

## Guidelines

**Code style**
- Python: follow [PEP 8](https://peps.python.org/pep-0008/). Type hints are required on all public functions.
- JavaScript: keep changes inside `index.html`; no build tools are used.
- Prefer clarity over cleverness — this project is meant to be readable by recruiters and other engineers.

**Commits**
- Use the imperative mood in commit messages (`Add X`, `Fix Y`, `Refactor Z`).
- Keep commits focused — one logical change per commit.

**Pull requests**
- Open a PR against `main`.
- Describe *what* changed and *why* in the PR body.
- If you add a new API integration, document the required environment variable in `.env.example` and in the README.

## Reporting issues

Please open a GitHub Issue with:
- A short description of the problem.
- Steps to reproduce.
- Expected vs. actual behavior.
- Your Python version and OS.

## What not to include

- Real API keys or credentials of any kind.
- Personally identifiable information (real names, emails, company data).
- Large binary files (videos, PDFs, compiled artifacts).

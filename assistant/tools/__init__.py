"""Tool implementations the agent can invoke.

GUI/screen/web modules import their heavy dependencies lazily so that headless
environments (CI, tests) can import the package without a display or browsers.
"""

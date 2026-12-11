"""The deadbeat command line client.

deadbeat runs a Python script on a schedule. This package is the client for
it: one dependency-free module set that talks to the public HTTP API at
https://api.deadbeat.dev.

There are no runtime dependencies on purpose. A CLI people reach for with
`uvx deadbeat` pays for every dependency twice, once in cold-start resolution
and again the first time one of them conflicts with something else in a
shared environment. The whole surface here is a dozen JSON endpoints, which
urllib covers.
"""

__version__ = "0.1.0"

# Working on agent-tool-base

- Python 3.11+, standard library only. Do not add dependencies.
- Run the tests with `python3 -m unittest discover -s tests`. Every change needs a test. Tests must not need the network, not even loopback, nor the real home: an installation runs them in a bubblewrap sandbox with home `/home/sandbox`. A failing test here blocks the update of every service that names this version.
- Several services run this code with their credentials next to it. It must never log, return or write anything of a request (request line, headers, body, token), a path or a secret. Errors shown to a client are fixed texts.
- The client of a request is the holder of the bearer token and nothing else. Do not add a way for a request to name its client, and do not weaken the checks in `server.py` (loopback Host, no Origin, constant-time token compare, limits) without a reason written into the pull request.
- Nothing service-specific belongs here: no tool, no credential, no config format of one service. If only one service needs it, it stays in that service.
- Version numbers are a promise to the services, which pin an exact version in `selfupdate.toml`: patch for fixes, minor for additions, major for anything a service must change for. The format of the access report (`access.SCHEMA`) is read by merlin-desk: changing it is a major version. Raise `__version__` in `agent_tool_base/version.py` in the same pull request. The owner publishes the release tag by hand.
- Code, comments, commit messages and pull requests are in English.

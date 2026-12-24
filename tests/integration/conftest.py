"""The same real-git laboratory as the security tests, on every listed git binary."""

from tests.security.conftest import (  # noqa: F401 - pytest finds fixtures by name
    _template,
    lab,
    pytest_generate_tests,
    snapshot,
)

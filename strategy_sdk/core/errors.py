"""The SDK's exceptions, each meaning defined once (CONVENTIONS §6: short nouns, no Error suffix). Standard library only."""


class StrategyInvalid(Exception):
    """A strategy class breaks the SDK's contract: a required section missing, a bad name, version, setting or warm-up. The message
    names the strategy and every problem found, so one load shows them all."""


class SettingsInvalid(Exception):
    """A settings file or a settings mapping does not fit the strategy's declared settings: an unknown key, a wrong type, a value
    outside its range or off its step. The message names the setting."""


class StrategyCheckFailed(Exception):
    """A check before or after a session failed (design S13): that strategy sends no signals that day. `check` is the check's
    code (for the email and the signal file), `detail` names the stock or the value that failed it."""

    def __init__(self, check: str, detail: str, checks: tuple = (), trail: tuple = (), durations: dict | None = None,
                 warnings: tuple = (), facts: dict | None = None) -> None:
        super().__init__(f"{check}: {detail}")
        self.check = check
        self.detail = detail
        self.checks = checks  # every check run before this one failed, and this one (for the email and the report)
        self.trail = trail  # the trail as far as the session got
        self.durations = dict(durations or {})
        self.warnings = tuple(warnings)  # the session's warnings so far
        self.facts = dict(facts or {})  # what the sections reported before it failed (the regime, for one)

    def __reduce__(self):  # noqa: ANN204 - its args are the joined message, so pickle rebuilds it from its parts (HPO's workers)
        return (type(self), (self.check, self.detail, self.checks, self.trail, self.durations, self.warnings, self.facts))


class LookaheadRefused(Exception):
    """A data port returned a row after the session's day (design 6.6 step 3: data cut at the run date)."""


class StateInvalid(Exception):
    """A value a strategy tried to keep in ctx.state is not plain JSON."""


class UniverseFileInvalid(ValueError):
    """A universe file that cannot be read (format in strategy_sdk.core.universes); the message names the file, line and field."""

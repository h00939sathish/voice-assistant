import pytest

from assistant import terminal_chain as tc


class TestParseTerminalChain:
    def test_bare_terminal(self):
        parsed = tc.parse_terminal_chain("Open a terminal.")
        assert parsed is not None
        assert parsed.command is None

    def test_terminal_and_run(self):
        parsed = tc.parse_terminal_chain("Open a terminal and run opencode")
        assert parsed is not None
        assert parsed.command == "opencode"

    def test_polite_prefix_and_trailing_words(self):
        parsed = tc.parse_terminal_chain(
            "Hey Jarvis, could you open a new terminal and run ls -la for me?"
        )
        assert parsed is not None
        assert parsed.command == "ls -la"

    def test_whisper_mishearing_of_a_terminal(self):
        parsed = tc.parse_terminal_chain(
            "Yes, open a heard terminal and open open code session in it."
        )
        assert parsed is not None
        assert parsed.command == "opencode"

    def test_powershell(self):
        parsed = tc.parse_terminal_chain("Open PowerShell")
        assert parsed is not None
        assert parsed.terminal == "powershell"

    def test_rejects_non_terminal_requests(self):
        assert tc.parse_terminal_chain("Open herder and open code session in it.") is None
        assert tc.parse_terminal_chain("Open the terminal app in settings.") is None
        assert tc.parse_terminal_chain("What is my name?") is None
        assert tc.parse_terminal_chain("") is None


class TestLaunch:
    def test_refuses_destructive_commands(self, monkeypatch):
        monkeypatch.setattr(tc.platform, "system", lambda: "Linux")
        reply = tc._launch(tc.TerminalCommand("terminal", "rm -rf /"))
        assert "did not run" in reply
        assert "destructive" in reply

    def test_spawns_linux_terminal_with_command(self, monkeypatch):
        spawned = []
        monkeypatch.setattr(tc.platform, "system", lambda: "Linux")
        monkeypatch.setattr(
            tc.shutil, "which", lambda name: "/usr/bin/foot" if name == "foot" else None
        )
        monkeypatch.setattr(tc, "_spawn", spawned.append)

        reply = tc._launch(tc.TerminalCommand("terminal", "opencode"))

        assert spawned == [["foot", "-e", "bash", "-lc", "opencode; exec bash"]]
        assert "opencode" in reply

    def test_spawns_windows_terminal_with_command(self, monkeypatch):
        spawned = []
        monkeypatch.setattr(tc.platform, "system", lambda: "Windows")
        monkeypatch.setattr(tc.shutil, "which", lambda name: None)
        monkeypatch.setattr(tc, "_spawn", spawned.append)
        monkeypatch.setenv("COMSPEC", "cmd.exe")

        tc._launch(tc.TerminalCommand("terminal", "opencode"))

        assert spawned[0][:4] == ["cmd.exe", "/c", "start", ""]
        assert spawned[0][-2:] == ["/k", "opencode"]

    def test_reports_missing_terminal(self, monkeypatch):
        monkeypatch.setattr(tc.platform, "system", lambda: "Linux")
        monkeypatch.setattr(tc.shutil, "which", lambda name: None)
        reply = tc._launch(tc.TerminalCommand("terminal", None))
        assert "could not find a terminal" in reply.lower()

    @pytest.mark.asyncio
    async def test_handler_returns_none_for_other_turns(self):
        assert await tc.handle_terminal_chain("What is my name?") is None

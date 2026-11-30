"""Tests for the report email: a spreadsheet only when there is something in it."""

import main
import send_email

SENT = []


class FakeSMTP:
    def __init__(self, *args):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, *args):
        pass

    def send_message(self, msg):
        SENT.append(msg)


def sent_messages(monkeypatch):
    SENT.clear()
    monkeypatch.setattr(send_email.smtplib, "SMTP", FakeSMTP)
    return SENT


def test_no_spreadsheet_sends_a_none_found_note(monkeypatch):
    sent = sent_messages(monkeypatch)
    send_email.email_spreadsheet(None, ["a@example.com"])
    (msg,) = sent
    assert not list(msg.iter_attachments())
    assert "No duplicate subscribers" in msg.get_content()


def test_spreadsheet_is_attached(monkeypatch, tmp_path):
    sent = sent_messages(monkeypatch)
    report = tmp_path / "report.xlsx"
    report.write_bytes(b"xlsx bytes")
    send_email.email_spreadsheet(str(report), ["a@example.com", "b@example.com"])
    assert len(sent) == 2
    for msg in sent:
        (attachment,) = msg.iter_attachments()
        assert attachment.get_filename() == "report.xlsx"


def run_pipeline(monkeypatch, tmp_path, emails):
    for var in main.REQUIRED_ENV_VARS:
        monkeypatch.setenv(var, "x")
    monkeypatch.setenv("RECIPS", "a@example.com")
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(main, "retrieve_emails", lambda: emails)
    calls = []
    monkeypatch.setattr(
        main, "email_spreadsheet", lambda name, recips: calls.append(name)
    )
    main.run()
    return calls


def test_run_without_duplicates_writes_no_spreadsheet(monkeypatch, tmp_path):
    calls = run_pipeline(monkeypatch, tmp_path, ["a@example.com", "b@example.com"])
    assert calls == [None]
    assert not (tmp_path / "files").exists()


def test_run_with_duplicates_sends_the_spreadsheet(monkeypatch, tmp_path):
    calls = run_pipeline(monkeypatch, tmp_path, ["john@gmail.com", "j.ohn@gmail.com"])
    (name,) = calls
    assert name.startswith("files/duplicate_emails_")
    assert (tmp_path / name).exists()

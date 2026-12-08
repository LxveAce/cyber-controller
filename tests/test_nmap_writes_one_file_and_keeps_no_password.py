"""The app controls the only output file. Saved scans must omit script argument values and count
hosts dropped at capacity. A fake engine runs in temporary directories without starting Nmap.
"""
from __future__ import annotations

import pytest

from src.core.recon.nmap_command import NmapCommandError, build_argv, parse_command


def writes_a_file(token: str) -> str:
    return (f"Nmap may read {token} as an option that writes an output file of its own, so it "
            "is refused. Cyber Controller keeps the scan's result: Output shows what Nmap "
            "printed, and Export gives XML, JSON or CSV. To see another of Nmap's formats in "
            "Output, give - as its file, as in -oG -. Write a long option with two hyphens, "
            "such as --open.")


# Each command, the word the refusal names, and what Nmap would write. "Guide" is Nmap's
# reference guide on output: the space after a format option is mandatory, and -oXscan.xml is
# the old -o with a normal output file named Xscan.xml. "Not stated" is not in the guide.
WRITES_A_FILE = [
    ("-oN outside.txt", "-oN"),          # guide: normal output to outside.txt
    ("-oNoutside.txt", "-oNoutside.txt"),  # guide: the old -o, a normal file Noutside.txt
    ("-oN=outside.txt", "-oN=outside.txt"),  # not stated: oN read as a long name
    ("--oN outside.txt", "--oN"),        # not stated: two hyphens
    ("--oN=outside.txt", "--oN=outside.txt"),  # not stated
    ("--oNoutside.txt", "--oNoutside.txt"),  # not stated
    ("-sV -oN outside.txt 192.0.2.1", "-oN"),  # guide, among other words
    ("-oN -- 192.0.2.1", "-oN"),         # guide: the next word is the file, here --
    ("-oG out.gnmap", "-oG"),            # guide: grepable output to out.gnmap
    ("-oGout.gnmap", "-oGout.gnmap"),    # guide: the old -o, a normal file Gout.gnmap
    ("-oG-", "-oG-"),                    # guide: the old -o, a normal file G-
    ("-oG=-", "-oG=-"),                  # not stated: oG read as a long name, or -o with G=-
    ("--oG=out.gnmap", "--oG=out.gnmap"),  # not stated
    ("-oS out.txt", "-oS"),              # guide: script kiddie output to out.txt
    ("-oM out.txt", "-oM"),              # not stated: the old name of -oG
    ("-oH out.html", "-oH"),             # not stated
    ("-oG -out.txt", "-oG"),             # guide: the next word is the file, here -out.txt
    ("-oG", "-oG"),                      # Nmap would take the first target as the file
    ("-o out.txt", "-o"),                # not stated: the old one-letter normal output
    ("-oout.txt", "-oout.txt"),          # guide: the old -o, a normal file out.txt
    ("-m out.txt", "-m"),                # not stated: the old one-letter machine output
    ("-Fo out.txt", "-Fo"),              # -F, then the old -o
    ("-Fm out.txt", "-Fm"),              # -F, then the old -m
]


@pytest.mark.parametrize("text, token", WRITES_A_FILE)
def test_an_option_that_writes_an_output_file_is_refused(text, token):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == writes_a_file(token)


@pytest.mark.parametrize("text", [
    "-oG -", "--oG=-", "--oG -", "-oN -", "-oS -", "-oM -", "-oH -", "-sV -oG - 192.0.2.1",
    "-sV -- -oNliteral", "-sV -- -o out.txt -m out.txt",
])
def test_a_format_printed_into_output_still_runs(text):
    command = parse_command(text)

    assert build_argv(command, "nmap", "scan.xml") == [
        "nmap", "-oX", "scan.xml", "--stats-every", "2s", *command.args]


@pytest.mark.parametrize("text, sentence", [
    ("-oX -", "Option -oX is reserved for CC's XML output; use Export."),
    ("--oX=-", "Option --oX=- is reserved for CC's XML output; use Export."),
    ("-oA -", "Option -oA would replace CC's scan output; use Export."),
    ("--oA -", "Option --oA would replace CC's scan output; use Export."),
])
def test_the_app_s_own_output_options_keep_their_reasons(text, sentence):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == sentence


@pytest.mark.parametrize("text", [
    "-open", "-osscan-guess", "-min-rate 100", "-max-retries 2", "-no-stylesheet", "-mtu 24",
    "-top-ports 20",
])
def test_a_one_hyphen_long_name_that_nmap_may_read_as_an_output_letter_is_refused(text):
    with pytest.raises(NmapCommandError) as error:
        parse_command(text)

    assert str(error.value) == writes_a_file(text.split()[0])
    assert "--open" in str(error.value)


@pytest.mark.parametrize("text", [
    "--open", "--osscan-guess", "--min-rate 100", "--max-retries 2", "--no-stylesheet",
    "--top-ports 20",
])
def test_the_same_long_name_with_two_hyphens_runs(text):
    assert parse_command(text).args == tuple(text.split())


def test_an_option_that_changes_packets_keeps_its_label_with_two_hyphens():
    assert parse_command("--mtu 24").level == "intrusive"


@pytest.mark.parametrize("text", [
    "--append-output", "--stylesheet local.xsl", "--webxml", "--no-stylesheet",
    "-iL list.txt", "--excludefile skip.txt", "--datadir nmapdata",
    "--script-args-file args.txt", "--script-updatedb", "-sV -p 80 -T4 -Pn -n -v -d",
])
def test_options_that_read_files_or_write_no_file_of_their_own_still_run(text):
    assert parse_command(text).args == tuple(text.split())

from importlib import import_module

import pytest


def command_module():
    return import_module("src.core.recon.nmap_command")


def test_quote_aware_command_keeps_targets_and_unknown_options():
    m = command_module()
    command = m.parse_command('nmap --script "default or (discovery and safe)" '
                              '--made-up-option 3 192.0.2.8')
    assert command.args == ("--script", "default or (discovery and safe)",
                            "--made-up-option", "3", "192.0.2.8")
    assert command.level == "routine"
    assert m.parse_command("nmap.exe -sV").args == ("-sV",)
    assert m.parse_command("").args == ()


@pytest.mark.parametrize("option", ["-oX file.xml", "-oXfile.xml", "-oA files",
                                    "-oAfiles", "--resume old.scan", "--resum old.scan",
                                    "--resu=old.scan"])
def test_reserved_output_and_resume_options_are_refused_specifically(option):
    m = command_module()
    with pytest.raises(m.NmapCommandError) as error:
        m.parse_command(option)
    assert option.split()[0] in str(error.value)


def test_each_output_and_resume_spelling_has_a_specific_reason():
    m = command_module()
    messages = []
    for option in ["-oX file", "-oXfile", "-oA base", "--resume f", "--resum f"]:
        with pytest.raises(m.NmapCommandError) as error:
            m.parse_command(option)
        messages.append(str(error.value))
    assert len(set(messages)) == 5


def test_unterminated_quote_is_a_readable_error():
    m = command_module()
    with pytest.raises(m.NmapCommandError, match="quote"):
        m.parse_command('--script "default')


@pytest.mark.parametrize("option", ["-S 192.0.2.1", "-S192.0.2.1", "-D 192.0.2.2",
                                    "--spoof-mac 02:00:00:00:00:01", "-f", "-ff",
                                    "--mtu 24", "--data abcd", "--data-string example",
                                    "--data-length 8", "-sI 192.0.2.3", "-sI192.0.2.3",
                                    "--proxies http://192.0.2.4", "-g 53", "-g53",
                                    "--source-port=53", "--badsum"])
def test_each_intrusive_option_names_its_trigger(option):
    m = command_module()
    command = m.parse_command(option)
    assert command.level == "intrusive"
    assert any(option.split()[0].split("=")[0] in reason for reason in command.reasons)


@pytest.mark.parametrize("category", ["intrusive", "brute", "exploit", "vuln", "fuzzer"])
def test_intrusive_script_categories(category):
    command = command_module().parse_command(f'--script "not {category}"')
    assert command.level == "intrusive"
    assert category in " ".join(command.reasons)


def test_script_boolean_expressions_and_notes():
    m = command_module()
    assert m.parse_command('--script "default and safe"').level == "routine"
    assert m.parse_command('--script "not dos"').level == "disruptive"
    assert m.parse_command('--script=dos -f').level == "disruptive"
    external = m.parse_command('--script "external and safe"')
    assert external.level == "routine"
    assert "third-party" in " ".join(external.notes)
    public = m.classify(("192.0.2.8",), public_targets=True)
    private = m.classify(("192.0.2.8",), public_targets=False)
    assert public.level == private.level == "routine"
    assert "public internet" in " ".join(public.notes)
    assert not private.notes


@pytest.mark.parametrize("script", ["./local.nse", "custom.nse", "C:/scripts/custom.nse"])
def test_local_script_file_has_an_intrusive_reason(script):
    command = command_module().parse_command(f'--script "{script}"')
    assert command.level == "intrusive"
    assert any("runs a script file from this computer" in reason for reason in command.reasons)


@pytest.mark.parametrize("text", ["-sn", "-sT", "-sS", "-sV", "-O", "-A", "-sC",
                                 "--traceroute", "--script default", "--script discovery"])
def test_routine_modes_do_not_raise_the_level(text):
    assert command_module().parse_command(text).level == "routine"


def test_argv_has_no_shell_and_owns_xml_output():
    m = command_module()
    command = m.parse_command('-sV "192.0.2.8;echo"')
    assert m.build_argv(command, "C:/Nmap/nmap.exe", "C:/scans/one/nmap.xml") == [
        "C:/Nmap/nmap.exe", "-oX", "C:/scans/one/nmap.xml", "--stats-every", "2s",
        "-sV", "192.0.2.8;echo",
    ]


@pytest.mark.parametrize("option", ["--stats-every 5s", "--stats-every=5s", "--stats-e 5s"])
def test_existing_stats_interval_is_not_overridden(option):
    m = command_module()
    command = m.parse_command(option)
    argv = m.build_argv(command, "nmap", "scan.xml")
    assert argv[3:] == list(command.args)
    assert argv[1:3] == ["-oX", "scan.xml"]


def test_profiles_have_distinct_ids_and_documented_scan_modes():
    m = command_module()
    assert len(m.PROFILES) >= 8
    assert len({profile.id for profile in m.PROFILES}) == len(m.PROFILES)
    options = {arg for profile in m.PROFILES for arg in profile.args}
    assert {"-sn", "-F", "-sV", "-A", "-p-", "-sU", "-sC", "--traceroute"} <= options
    assert all(profile.label and profile.description for profile in m.PROFILES)


@pytest.mark.parametrize("text", ["-resume saved.nmap", "-resum saved.nmap"])
def test_single_hyphen_resume_refused(text):
    from src.core.recon.nmap_command import NmapCommandError, parse_command

    with pytest.raises(NmapCommandError, match="resume"):
        parse_command(text)


@pytest.mark.parametrize("text,level", [
    ("-script dos 192.0.2.1", "disruptive"),
    ("-script=intrusive 192.0.2.1", "intrusive"),
    ("-spoof-mac 0 192.0.2.1", "intrusive"),
    ("-data-string test 192.0.2.1", "intrusive"),
    ("-fff 192.0.2.1", "intrusive"),
])
def test_long_only_and_grouped_fragment_labels(text, level):
    from src.core.recon.nmap_command import parse_command

    assert parse_command(text).level == level


def test_single_hyphen_stats_interval_preserved():
    from src.core.recon.nmap_command import build_argv, parse_command

    assert build_argv(parse_command("-stats-every 4s"), "nmap", "scan.xml") == [
        "nmap", "-oX", "scan.xml", "-stats-every", "4s",
    ]


def test_end_of_options_preserves_targets_and_owned_options():
    from src.core.recon.nmap_command import build_argv, parse_command

    command = parse_command("-- -oXliteral -resume -script dos --stats-every")
    assert command.level == "routine"
    assert build_argv(command, "nmap", "scan.xml") == [
        "nmap", "-oX", "scan.xml", "--stats-every", "2s",
        "--", "-oXliteral", "-resume", "-script", "dos", "--stats-every",
    ]


@pytest.mark.parametrize("option", ["-nfff", "-rf", "-fsS", "-nS192.0.2.1", "-nsI"])
def test_grouped_short_options_keep_labels(option):
    from src.core.recon.nmap_command import parse_command

    assert parse_command(option).level == "intrusive"


@pytest.mark.parametrize("option", ["-vfff", "-pS", "-dfff", "-sS", "-PE", "-iLfile"])
def test_option_arguments_are_not_grouped_flags(option):
    from src.core.recon.nmap_command import parse_command

    assert parse_command(option).level == "routine"


@pytest.mark.parametrize("text", ["--oX file.xml", "--oX=file.xml", "--oA base", "--oA=base"])
def test_double_hyphen_output_options_refused(text):
    from src.core.recon.nmap_command import NmapCommandError, parse_command

    with pytest.raises(NmapCommandError, match="output"):
        parse_command(text)


def test_a_legacy_normal_output_group_is_refused_as_a_second_file():
    from src.core.recon.nmap_command import NmapCommandError, parse_command

    with pytest.raises(NmapCommandError) as error:
        parse_command("-FoXfile 192.0.2.1")
    assert str(error.value).startswith(
        "Nmap may read -FoXfile as an option that writes an output file of its own")
    assert "reserved for CC's XML output" not in str(error.value)


from src.core.recon.nmap_command import SCRIPT_NAMES_NOTE, parse_command  # noqa: E402


@pytest.mark.parametrize("script, level", [
    ("http-vuln-cve2017-5638", "intrusive"),
    ("ftp-brute", "intrusive"),
    ("smb-vuln-ms17-010", "intrusive"),
    ("http-form-fuzzer", "intrusive"),
    ("dns-fuzz", "intrusive"),
    ("http-shellshock-exploit", "intrusive"),
    ("http-slowloris-dos", "disruptive"),
    ("ipv6-ra-flood", "disruptive"),
    ("smb-vuln-*", "intrusive"),
])
def test_a_script_named_directly_is_labelled_from_the_parts_of_its_name(script, level):
    command = parse_command(f"--script {script}")
    assert command.level == level
    assert any(script.rstrip("*") in reason for reason in command.reasons), command.reasons


@pytest.mark.parametrize("script", [
    "http-title", "http-vulnerability", "ssl-cert", "broadcast-ping", "dosbox-info",
    "http-floodgate", "brutus-banner",
])
def test_a_name_is_matched_by_whole_parts_only(script):
    command = parse_command(f"--script {script}")
    assert command.level == "routine" and command.reasons == ()


def test_the_strongest_label_of_several_scripts_wins():
    command = parse_command("--script http-title,ftp-brute,http-slowloris-dos")
    assert command.level == "disruptive"
    assert len(command.reasons) == 2


def test_using_script_adds_the_note_about_how_scripts_are_labelled():
    assert SCRIPT_NAMES_NOTE in parse_command("--script http-title").notes
    assert SCRIPT_NAMES_NOTE in parse_command("--script=vuln").notes
    assert SCRIPT_NAMES_NOTE not in parse_command("-sC").notes
    assert SCRIPT_NAMES_NOTE not in parse_command("-sV -p 80").notes
    assert SCRIPT_NAMES_NOTE not in parse_command("-sV -- --script").notes

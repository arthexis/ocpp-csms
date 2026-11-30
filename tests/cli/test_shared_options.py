"""Shared argument builders preserve existing parser namespaces and defaults."""
import argparse
from ocpp_csms.cli.options import add_cp, add_connector, add_json, add_time_bounds


def test_shared_selectors_and_json():
    parser = argparse.ArgumentParser()
    add_cp(parser)
    add_connector(parser)
    add_json(parser)
    args = parser.parse_args(["--cp", "CP1", "-c", "2", "-j"])
    assert (args.charger, args.connector, args.json) == ("CP1", 2, True)
    assert parser.parse_args(["--cp", "CP2", "--connector", "0"]).charger == "CP2"


def test_shared_time_and_limit():
    from ocpp_csms.cli import build_parser
    parser, _ = build_parser()
    args = parser.parse_args(["events", "--since", "7d", "--until", "1d", "-n", "20"])
    assert (args.since, args.until, args.limit) == ("7d", "1d", "20")

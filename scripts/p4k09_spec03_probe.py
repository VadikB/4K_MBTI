"""Capture comparable SPEC.03 h1 requests and optionally send only E01_UPDATE."""

import argparse
import json
from pathlib import Path

from Api.cycle_execution_manifest import BATTERY_V07_CASE_PACKAGE, BATTERY_V07_SCENARIO_PACKAGE, ROOT
from Api.m5_battery_contract import load_scenario
from Api.m5_passport_generation import load_bank_case


class ReachedUpdate(Exception):
    pass


class CaptureUpdate:
    def __init__(self, adapter, prefix):
        self.adapter = adapter
        self.prefix = prefix

    def decide(self, *, rule, text, turn_id, context):
        key = rule["rule_id"]
        if key == "E01_UPDATE":
            self.rule = rule
            self.messages, self.request = self.adapter._request(rule, text, context)
            raise ReachedUpdate
        # Reuse the two prior observed decisions only to reach the original decision boundary.
        return self.adapter._read_decision(rule, turn_id, self.prefix[key])

"""Keep central upload capabilities out of diagnostics logs and evidence."""
from __future__ import annotations

import logging
import re
import traceback

CAPABILITY = re.compile(r"/api/diagnostics/uploads/([a-f0-9]{64})(?:/|\b)")
HEX_CAPABILITY = re.compile(r"(?<![a-fA-F0-9])[a-fA-F0-9]{64}(?![a-fA-F0-9])")


class DiagnosticCapabilityFilter(logging.Filter):
    def filter(self, record):
        # Raw OCPP schema errors, vendor echoes and exception messages can
        # contain a capability even without its URL prefix. Do not emit them.
        if record.name.startswith(("ocpp","websockets")):
            message = record.getMessage()
            if record.exc_info:
                message += "".join(traceback.format_exception(*record.exc_info))
            if HEX_CAPABILITY.search(message):
                record.msg = "Diagnostic capability-bearing log record suppressed"
                record.args = ()
                record.exc_info = None
                record.exc_text = None
                record.stack_info = None
        return True


def install_filter():
    for handler in logging.getLogger().handlers:
        handler.addFilter(DiagnosticCapabilityFilter())
    for name in ("ocpp","websockets"):
        logging.getLogger(name).addFilter(DiagnosticCapabilityFilter())

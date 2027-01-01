"""Constants shared by the home-security plugin.

Everything here is plain data so the state machine, configuration importer, rules
engine and CLI agree on one vocabulary. Timestamps are always UTC epoch seconds;
ISO-8601 strings are only for input/output and audit rows.
"""

from __future__ import annotations

PLUGIN_NAME = "home-security"
TOOLSET = "homesec"
VERSION = "0.1.0"
DB_FILENAME = "home_security.db"
REPORT_VERSION = 1

# Alarm modes. `disarmed` is the mode while the system is idle; the four armed
# modes are the targets accepted by home_arm().
ARM_MODES = ("away", "home", "night", "vacation")
ALL_MODES = ("disarmed",) + ARM_MODES

# Alarm state machine.
STATES = (
    "idle",
    "exit_pending",
    "armed",
    "entry_pending",
    "alarm",
    "escalating",
    "acknowledged",
    "resolved",
)
ACTIVE_ALARM_STATES = ("alarm", "escalating", "acknowledged")
PENDING_STATES = ("exit_pending", "entry_pending")

SEVERITIES = ("debug", "info", "warning", "error", "critical")
SEVERITY_RANK = {"debug": 0, "info": 1, "warning": 2, "error": 3, "critical": 4}

# Arming classes. Life-safety zones are always active and never block arming.
ZONE_KINDS = ("entry_exit", "perimeter", "interior", "life_safety", "outdoor", "custom")
LIFE_SAFETY_TYPES = frozenset({"smoke", "co", "water", "panic", "freeze", "heat"})
SENSOR_TYPES = (
    "contact", "door", "window", "motion", "glass", "smoke", "co", "water",
    "panic", "freeze", "heat", "vibration", "other",
)
DEVICE_KINDS = ("siren", "light", "lock", "camera", "switch", "other")
DEVICE_COMMAND_KINDS = {
    "siren_on": ("siren",),
    "siren_off": ("siren",),
    "siren_pulse": ("siren",),
    "light_on": ("light",),
    "light_off": ("light",),
    "lock_unlock": ("lock",),
    "lock_lock": ("lock",),
    "snapshot": ("camera",),
    "on": ("switch", "other", "siren", "light"),
    "off": ("switch", "other", "siren", "light"),
}
DEVICE_COMMANDS = tuple(DEVICE_COMMAND_KINDS)

# Credential/lockout policy. Five bad codes inside five minutes lock the keypad
# for five minutes. Codes are never stored or logged in plaintext.
PBKDF2_ITERATIONS = 210_000
CODE_MIN_LENGTH = 4
CODE_MAX_LENGTH = 12
LOCKOUT_MAX_ATTEMPTS = 5
LOCKOUT_WINDOW_SECONDS = 300
LOCKOUT_SECONDS = 300
LOW_BATTERY_PERCENT = 20

# Optional secrets the plugin can read for outbound webhooks. Site configuration
# names one of these in a `token_env` field; no secret is ever written to SQLite
# or returned by a tool.
SECRET_DEVICE_TOKEN = "EVA_HOMESEC_DEVICE_TOKEN"
SECRET_NOTIFY_TOKEN = "EVA_HOMESEC_NOTIFY_TOKEN"
SECRET_VOICE_TOKEN = "EVA_HOMESEC_VOICE_TOKEN"
ALLOWED_TOKEN_ENVS = (SECRET_DEVICE_TOKEN, SECRET_NOTIFY_TOKEN, SECRET_VOICE_TOKEN)

# Configuration defaults (seconds unless noted).
DEFAULT_EXIT_DELAY = 60
DEFAULT_ENTRY_DELAY = 30
DEFAULT_ESCALATION_DELAY = 30
DEFAULT_LIFE_SAFETY_ESCALATION_DELAY = 0
DEFAULT_SUPERVISION_SECONDS = 0
DEFAULT_SIREN_PULSE_SECONDS = 30
DEFAULT_SCHEDULE_WINDOW_SECONDS = 300
DEFAULT_RULE_COOLDOWN = 60
DEFAULT_NOTIFY_COOLDOWN = 300

# Built-in rule identifiers. Configuration may override one by using the same id.
BUILTIN_RULE_PREFIX = "builtin_"

# Event kinds that are part of the action/response narrative in a report.
ACTION_EVENT_KINDS = (
    "arming_started", "armed", "arm_failed", "arm_blocked", "disarm",
    "duress_disarm", "entry_delay_started", "alarm", "panic", "escalating",
    "alarm_acknowledged", "alarm_resolved", "system_reset", "device_command",
    "rule_fired", "notify_sent", "notify_failed", "incident_opened",
    "incident_updated", "incident_acknowledged", "incident_closed",
    "authority_plan_generated", "authority_call_confirmed",
    "authority_call_ready_to_dial", "authority_call_requested",
    "authority_call_failed", "schedule_applied", "schedule_skipped",
)

# Tool names in registration order; plugin.yaml's provides_tools is derived from these.
TOOL_NAMES = (
    "home_import",
    "home_status",
    "home_sensors",
    "home_arm",
    "home_disarm",
    "home_panic",
    "home_evaluate",
    "home_events",
    "home_rules",
    "home_device_command",
    "home_escalate_plan",
    "home_confirm_authority_call",
    "home_incident",
    "home_report",
    "home_users",
    "home_schedule_check",
)
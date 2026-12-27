"""What a person does when software cannot help."""

from quantdesk.emergency.models import Contact

STEPS = (
    "Look at your positions in the broker's own app or website.",
    "If this program does not react, use the command line on this computer, in the project folder: "
    "docker compose --env-file .env -f infra/docker-compose.yml exec watchdog "
    "python -m quantdesk.apps.watchdog flatten --yes",
    "Before you sell or buy back something by hand, cancel the open orders for it at the broker. Otherwise "
    "both can be filled, and a new position begins.",
    "If the broker cannot be reached by software, call them. Say your account number, which positions you "
    "want to close, and that you want limit orders.",
    "Write down the time, the name of the person you spoke to, and what was agreed.",
    "Do not go back to normal before the records and the broker agree again.",
)


def reach(contact: Contact) -> str:
    """One sentence for an alert."""
    if not contact.phone and not contact.website:
        return "No phone number of the broker was filled in. Look on its website."
    return "Call the broker: " + ", ".join(part for part in (contact.phone, contact.website) if part) + "."


def text(contact: Contact) -> str:
    lines = [f"{number}. {step}" for number, step in enumerate(STEPS, 1)]
    return "\n".join([*lines, reach(contact)])

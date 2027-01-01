import logging
import signal
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from django.conf import settings

from notifications.services import process_due_reminders


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Poll enabled habit reminders and create due notifications."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=settings.REMINDER_WORKER_INTERVAL_SECONDS,
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Run one polling cycle and exit.",
        )

    def handle(self, *args, **options):
        interval = options["interval"]
        run_once = options["once"]

        if interval < 5 or interval > 3600:
            raise CommandError("--interval must be between 5 and 3600 seconds.")

        stopping = False

        def stop_handler(signum, frame):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, stop_handler)
        signal.signal(signal.SIGINT, stop_handler)

        self.stdout.write(
            self.style.SUCCESS(
                f"Reminder worker started (interval={interval}s)."
            )
        )

        while not stopping:
            close_old_connections()
            try:
                result = process_due_reminders()
                if result["created"]:
                    self.stdout.write(
                        f"Created {result['created']} notification(s); "
                        f"checked {result['processed']} reminder(s)."
                    )
            except Exception:
                logger.exception("Reminder worker polling cycle failed")
            finally:
                close_old_connections()

            if run_once:
                break

            # Sleep in short increments so SIGTERM is handled promptly.
            for _ in range(interval):
                if stopping:
                    break
                time.sleep(1)

        self.stdout.write(self.style.SUCCESS("Reminder worker stopped."))

"""Read-only management command to inspect live payment, webhook, GeoIP, and CountryGate readiness."""

import json
from django.core.management.base import BaseCommand
from apps.marketplace.payments.service import PaymentService


class Command(BaseCommand):
    help = "Check payment provider credentials, webhook secret safety, GeoIP trust, and CountryGate readiness without printing secrets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Emit the full readiness report as formatted JSON.",
        )

    def handle(self, *args, **options):
        report = PaymentService.get_payment_readiness_report()
        if options.get("as_json"):
            self.stdout.write(json.dumps(report, indent=2))
            return

        self.stdout.write(
            f"DriverXtra Payment Readiness | debug={report['debug']} | "
            f"payment_test_mode={report['payment_test_mode_setting']} | "
            f"registered_countries={report['total_registered_countries']} | "
            f"enabled_countries={','.join(report['enabled_countries']) or 'none'}"
        )
        for name, info in report["providers"].items():
            self.stdout.write(
                f"  - {name}: test_mode={info['test_mode']}, configured={info['is_configured']}, "
                f"webhook_secret_valid={info['has_valid_webhook_secret']}, is_ready={info['is_ready']}"
            )
        geo = report["geoip"]
        self.stdout.write(
            f"  - GeoIP: trust_cdn={geo['trust_cdn_headers']}, "
            f"trusted_ips={geo['trusted_proxy_ips_configured']}, "
            f"trusted_cidrs={geo['trusted_proxy_cidrs_configured']}, "
            f"geoip_db={geo['geoip_db_configured']}"
        )

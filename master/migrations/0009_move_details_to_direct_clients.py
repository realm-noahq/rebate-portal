"""Move bank details and contacts from master lines into the Direct clients table.

One direct client per rebate group + investor (name, number and contacts the same); lines paid directly then
point at their client. Covers the Direct clients platform and any other line that had bank details or
contacts (Pitcher Partners). Each new client gets a "Created" entry in its change history.
"""
from django.db import migrations
from django.utils import timezone

REASON = "Moved from the master lines' payment details / contacts"


def forwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    DirectClient = apps.get_model("master", "DirectClient")
    HistoricalDirectClient = apps.get_model("master", "HistoricalDirectClient")

    lines = RebateLine.objects.select_related("platform").filter(group__isnull=False).order_by("row_id")
    clients = {}
    for line in lines:
        direct = line.platform.name == "Direct_clients"
        if not direct and not (line.payment_details.strip() or line.contact_emails.strip()):
            continue
        name = line.dealer_group.strip() if direct else ""
        number = line.managed_portfolio.strip() if direct else ""
        key = (line.group_id, name.lower(), number, line.contact_emails.strip())
        client = clients.get(key)
        if client is None:
            client = DirectClient.objects.create(group_id=line.group_id, investor_name=name, investor_number=number,
                                                 bank_details=line.payment_details.strip(),
                                                 contact_emails=line.contact_emails.strip())
            clients[key] = client
        elif not client.bank_details and line.payment_details.strip():
            client.bank_details = line.payment_details.strip()
            client.save()
        line.direct_client_id = client.pk
        line.save(update_fields=["direct_client"])

    now = timezone.now()
    for c in clients.values():
        HistoricalDirectClient.objects.create(
            id=c.pk, group_id=c.group_id, investor_name=c.investor_name, investor_number=c.investor_number,
            bank_details=c.bank_details, contact_emails=c.contact_emails, notes=c.notes,
            history_date=now, history_type="+", history_change_reason=REASON)


def backwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    for line in RebateLine.objects.filter(direct_client__isnull=False).select_related("direct_client"):
        line.payment_details = line.direct_client.bank_details
        line.contact_emails = line.direct_client.contact_emails
        line.direct_client = None
        line.save(update_fields=["payment_details", "contact_emails", "direct_client"])
    apps.get_model("master", "DirectClient").objects.all().delete()
    apps.get_model("master", "HistoricalDirectClient").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("master", "0008_direct_client_table")]
    operations = [migrations.RunPython(forwards, backwards)]

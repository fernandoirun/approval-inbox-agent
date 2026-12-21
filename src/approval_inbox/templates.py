"""Reply templates. The model picks one by id and fills up to three short slots.

The slot text is the one part of a reply that a model writes. It is constrained
by ``schema.py`` and always shown to the reviewer inside the draft, but it is
not fixed text. Replies are in Spanish because the sample business is."""

from __future__ import annotations

from string import Template

from .models import Analysis, Category, Draft, Email

BUSINESS_NAME = "Instalaciones Lumen"
BUSINESS_ADDRESS = "hola@lumen.example.com"
SIGNATURE = f"Un saludo,\n{BUSINESS_NAME}\nhttps://lumen.example.com"

NO_REPLY = "no_reply"        # spam: nothing is drafted
FALLBACK = "general_ack"     # neutral acknowledgement, uses no slots
MAX_SUBJECT_CHARS = 150

TEMPLATES: dict[str, str] = {
    "quote_reply": (
        "Gracias por escribirnos. Hemos recibido su solicitud de presupuesto para $topic.\n\n"
        "Para darle un precio cerrado necesitamos ver la instalación. Le propondremos una "
        "visita sin compromiso en los próximos días laborables.\n\n"
        "Mientras tanto, puede ver cómo preparamos los presupuestos en "
        "https://lumen.example.com/presupuestos"
    ),
    "appointment_reply": (
        "Hemos recibido su petición de cambio de cita. Revisamos la agenda y le confirmamos "
        "la nueva fecha por este mismo correo. Su cita actual no se modifica hasta entonces."
    ),
    "invoice_reply": (
        "Hemos recibido su consulta sobre $reference. La revisamos con administración y le "
        "respondemos con el detalle en un plazo de dos días laborables."
    ),
    "fault_reply": (
        "Hemos recibido su aviso de avería y lo hemos marcado como prioritario. Nos pondremos "
        "en contacto con usted lo antes posible para concretar la visita.\n\n"
        "Si nota olor a quemado, chispas o calor en el cuadro eléctrico, baje el interruptor "
        "general y no manipule la instalación hasta que lleguemos."
    ),
    "complaint_reply": (
        "Sentimos lo ocurrido. Hemos pasado su mensaje a la persona responsable del trabajo, "
        "que le responderá personalmente con una explicación y una solución."
    ),
    "general_ack": (
        "Gracias por su mensaje. Lo hemos recibido y una persona del equipo le responderá "
        "personalmente."
    ),
}

TEMPLATE_IDS: tuple[str, ...] = (*TEMPLATES, NO_REPLY)

# Which templates a category may use. A model cannot answer an invoice
# question with the quote template, or silence a complaint with ``no_reply``.
ALLOWED_TEMPLATES: dict[Category, frozenset[str]] = {
    Category.QUOTE_REQUEST: frozenset({"quote_reply", FALLBACK}),
    Category.APPOINTMENT_CHANGE: frozenset({"appointment_reply", FALLBACK}),
    Category.INVOICE_QUESTION: frozenset({"invoice_reply", FALLBACK}),
    Category.FAULT_REPORT: frozenset({"fault_reply", FALLBACK}),
    Category.COMPLAINT: frozenset({"complaint_reply", FALLBACK}),
    Category.SPAM: frozenset({NO_REPLY}),
    Category.OTHER: frozenset({FALLBACK}),
}


def template_text(template_id: str) -> str:
    """Fixed text of a template, signature included (used for the URL allow-list)."""
    return f"{TEMPLATES[template_id]}\n\n{SIGNATURE}"


def render(analysis: Analysis, email: Email) -> Draft | None:
    """Build the reply draft, or ``None`` when the template is ``no_reply``.

    The recipient is always the original sender: there is no slot, field or
    template variable through which a model could name another one.
    """
    if analysis.template_id == NO_REPLY:
        return None
    name = analysis.slots.get("customer_name", "")
    reference = analysis.slots.get("reference", "")
    body = Template(TEMPLATES[analysis.template_id]).substitute(
        topic=analysis.slots.get("topic") or "su instalación",
        reference=f"la factura {reference}" if reference else "su factura",
    )
    subject = " ".join(email.subject.split())
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    return Draft(
        to=email.sender_address,
        subject=subject[:MAX_SUBJECT_CHARS],
        body=f"Hola {name}:\n\n{body}\n\n{SIGNATURE}" if name else f"Hola:\n\n{body}\n\n{SIGNATURE}",
        in_reply_to=email.message_id,
        template_id=analysis.template_id,
    )

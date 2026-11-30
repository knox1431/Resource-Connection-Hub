#!/usr/bin/env python3
"""Generate the RCH Tenant Portal client guide from verified product text and screenshots."""
from pathlib import Path
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, PageBreak, Table,
    TableStyle, Image, KeepTogether, HRFlowable, ListFlowable, ListItem,
)
from reportlab.platypus.tableofcontents import TableOfContents
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase import pdfmetrics

ROOT = Path(__file__).resolve().parent
SCREEN = ROOT / "screenshots"
OUTPUT = ROOT / "RCH_Tenant_Portal_User_Guide.pdf"
NAVY = colors.HexColor("#101722")
INK = colors.HexColor("#172033")
BLUE = colors.HexColor("#3767dc")
PALE = colors.HexColor("#eef3ff")
MUTED = colors.HexColor("#58677d")
BORDER = colors.HexColor("#ccd5e2")
GREEN = colors.HexColor("#18794e")
AMBER = colors.HexColor("#8b5b00")
RED = colors.HexColor("#a12d35")

styles = getSampleStyleSheet()
styles.add(ParagraphStyle(name="CoverKicker", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=10, leading=14, textColor=BLUE, spaceAfter=16, alignment=TA_CENTER))
styles.add(ParagraphStyle(name="CoverTitle", parent=styles["Title"], fontName="Helvetica-Bold", fontSize=32, leading=37, textColor=INK, alignment=TA_CENTER, spaceAfter=14))
styles.add(ParagraphStyle(name="CoverSub", parent=styles["Normal"], fontSize=14, leading=21, textColor=MUTED, alignment=TA_CENTER, spaceAfter=18))
styles.add(ParagraphStyle(name="H1RCH", parent=styles["Heading1"], fontName="Helvetica-Bold", fontSize=19, leading=24, textColor=INK, spaceBefore=8, spaceAfter=12, keepWithNext=True))
styles.add(ParagraphStyle(name="H2RCH", parent=styles["Heading2"], fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=BLUE, spaceBefore=9, spaceAfter=6, keepWithNext=True))
styles.add(ParagraphStyle(name="BodyRCH", parent=styles["BodyText"], fontName="Helvetica", fontSize=9.2, leading=13.7, textColor=INK, spaceAfter=6))
styles.add(ParagraphStyle(name="SmallRCH", parent=styles["BodyText"], fontSize=7.7, leading=10.5, textColor=MUTED, spaceAfter=4))
styles.add(ParagraphStyle(name="CaptionRCH", parent=styles["BodyText"], fontSize=8, leading=11, textColor=MUTED, alignment=TA_CENTER, spaceBefore=4, spaceAfter=12))
styles.add(ParagraphStyle(name="TableHeadRCH", parent=styles["BodyText"], fontName="Helvetica-Bold", fontSize=7.8, leading=10, textColor=colors.white))
styles.add(ParagraphStyle(name="TableCellRCH", parent=styles["BodyText"], fontSize=7.6, leading=10.2, textColor=INK, spaceAfter=0))
styles.add(ParagraphStyle(name="CalloutRCH", parent=styles["BodyText"], fontSize=9, leading=13.2, textColor=INK, backColor=PALE, borderColor=BLUE, borderWidth=0.6, borderPadding=8, spaceBefore=5, spaceAfter=9))
styles.add(ParagraphStyle(name="TOC1RCH", parent=styles["Normal"], fontName="Helvetica-Bold", fontSize=9.5, leading=14, textColor=INK, leftIndent=0, firstLineIndent=0, spaceBefore=2))
styles.add(ParagraphStyle(name="TOC2RCH", parent=styles["Normal"], fontSize=8.5, leading=12, textColor=MUTED, leftIndent=15, firstLineIndent=0))


def P(text, style="BodyRCH"):
    return Paragraph(text, styles[style])


def bullets(items, numbered=False):
    flow = []
    for item in items:
        flow.append(ListItem(P(item), leftIndent=8))
    options = {"bulletType": "1", "start": "1"} if numbered else {"bulletType": "bullet", "bulletChar": "•"}
    return ListFlowable(flow, leftPadding=18, bulletFontName="Helvetica", bulletFontSize=8, spaceAfter=7, **options)


def table(rows, widths=None, header=True):
    processed = []
    for r, row in enumerate(rows):
        processed.append([P(str(cell), "TableHeadRCH" if header and r == 0 else "TableCellRCH") for cell in row])
    t = Table(processed, colWidths=widths, repeatRows=1 if header else 0, hAlign="LEFT")
    ts = [
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.35, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
    ]
    if header:
        ts.append(("BACKGROUND", (0, 0), (-1, 0), NAVY))
        if len(rows) > 1:
            ts.append(("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f6f8fb")]))
    t.setStyle(TableStyle(ts))
    return t


def figure(name, caption, max_height=4.55):
    path = SCREEN / name
    if not path.exists():
        return P(f"Screenshot not available: {name}", "SmallRCH")
    img = Image(str(path))
    max_width = 6.9 * inch
    scale = min(max_width / img.imageWidth, max_height * inch / img.imageHeight)
    img.drawWidth = img.imageWidth * scale
    img.drawHeight = img.imageHeight * scale
    return KeepTogether([img, P(caption, "CaptionRCH")])


class GuideDoc(BaseDocTemplate):
    def __init__(self, filename, **kwargs):
        super().__init__(filename, pagesize=letter, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.75 * inch, bottomMargin=0.65 * inch, title="RCH Tenant Portal User Guide", author="Resource Coordination Hub", **kwargs)
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="normal", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate(id="main", frames=frame, onPage=self.draw_chrome)])

    def beforeDocument(self):
        self._has_outline_root = False

    def draw_chrome(self, canvas, doc):
        w, h = letter
        canvas.saveState()
        if doc.page > 1:
            canvas.setStrokeColor(BORDER)
            canvas.setLineWidth(0.6)
            canvas.line(0.8 * inch, h - 0.48 * inch, w - 0.8 * inch, h - 0.48 * inch)
            canvas.setFont("Helvetica-Bold", 7.5)
            canvas.setFillColor(BLUE)
            canvas.drawString(0.8 * inch, h - 0.39 * inch, "RCH  |  TENANT PORTAL USER GUIDE")
        canvas.setStrokeColor(BORDER)
        canvas.setLineWidth(0.5)
        canvas.line(0.8 * inch, 0.47 * inch, w - 0.8 * inch, 0.47 * inch)
        canvas.setFillColor(MUTED)
        canvas.setFont("Helvetica", 7.4)
        canvas.drawString(0.8 * inch, 0.32 * inch, "Client documentation  |  Sandbox capabilities are labeled")
        canvas.drawRightString(w - 0.8 * inch, 0.32 * inch, f"{doc.page}")
        canvas.restoreState()

    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph):
            name = flowable.style.name
            if name in ("H1RCH", "H2RCH"):
                level = 0 if name == "H1RCH" else 1
                # Cover callouts may use the H2 style before the first real section.
                # PDF outlines cannot begin at depth 1, so promote those to roots.
                if level == 1 and not getattr(self, "_has_outline_root", False):
                    level = 0
                if name == "H1RCH":
                    self._has_outline_root = True
                text = flowable.getPlainText()
                key = f"toc-{self.page}-{len(text)}-{abs(hash(text)) % 100000}"
                self.canv.bookmarkPage(key)
                self.canv.addOutlineEntry(text[:90], key, level=level, closed=(level == 0))
                self.notify("TOCEntry", (level, text, self.page, key))


def heading(text, level=1):
    return P(text, "H1RCH" if level == 1 else "H2RCH")


story = []
# Cover
story += [Spacer(1, 0.72 * inch), P("RESOURCE COORDINATION HUB", "CoverKicker")]
logo = Table([[P("<font color='white'><b>RC</b></font>", "CoverSub")]], colWidths=[0.92 * inch], rowHeights=[0.72 * inch], hAlign="CENTER")
logo.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY), ("BOX", (0, 0), (-1, -1), 1.2, BLUE), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("LEFTPADDING", (0,0),(-1,-1),5), ("RIGHTPADDING", (0,0),(-1,-1),5)]))
story += [logo, Spacer(1, 0.25 * inch), P("Tenant Portal<br/>User Guide", "CoverTitle"), P("A practical guide to connecting systems, synchronizing records, coordinating approvals, and reviewing governance activity in RCH.", "CoverSub"), Spacer(1, 0.15 * inch), HRFlowable(width="70%", thickness=2, color=BLUE, hAlign="CENTER"), Spacer(1, 0.22 * inch)]
story.append(table([["Document", "Version", "Updated", "Audience"], ["Client user manual", "1.0", "30 November 2026", "Tenant owners and operators"]], widths=[1.8*inch, 0.9*inch, 1.55*inch, 1.8*inch]))
story += [Spacer(1, 0.32 * inch), P("Implementation note", "H2RCH"), P("This guide describes the local RCH Tenant Portal as inspected and exercised on 30 November 2026. Screenshots use fictional demo records and the non-production Local Test Provider. The guide labels live-provider features separately; a Local Test Provider or mocked Telegram result is not proof of live CRM, IMS, VMS, or Telegram delivery.", "CalloutRCH"), PageBreak()]

# ToC
story += [heading("Contents", 1), P("Select a section below in a PDF reader that supports bookmarks. Page numbers are generated from the final layout.", "SmallRCH")]
toc = TableOfContents()
toc.levelStyles = [styles["TOC1RCH"], styles["TOC2RCH"]]
toc.dotsMinLevel = 0
story += [toc, PageBreak()]

story += [heading("1. How to read this guide", 1), P("RCH provides one workspace for tenant-owned connections, resource discovery, mapping, synchronization, operational records, procurement coordination, notifications, and governance. A page may show an empty state until the tenant has connected a provider and persisted data.")]
story.append(table([["Label", "Meaning"], ["Available", "The Tenant Portal exposes the described page or action. Use your tenant role and configured connections to access it."], ["Sandbox-only", "The behavior was demonstrated using the Local Test Provider or a mock transport. It does not perform an operation in a real external system."], ["Requires external setup", "A provider URL, tenant credentials, HTTPS callback endpoint, provider permissions, or live Telegram bot must be configured and verified first."], ["Not verified / not available in this guide", "The action could not be established from the tested environment. Do not rely on it for production operations until separately verified."]], widths=[1.55*inch, 5.0*inch]))
story += [heading("How the pages fit together", 2), P("Connections establish a tenant-owned path to a provider. Discovery records the provider's resources and capabilities. Mappings describe how external fields become RCH canonical fields. Synchronization imports or updates authorized records. Catalog and workflow pages consume those canonical records. Audit and governance pages show the recorded operations and tenant requests.")]
story += [heading("First-time onboarding checklist", 2), bullets(["Confirm the tenant workspace and assign an owner or operator who is allowed to configure connections.", "Collect the provider's base URL, supported authentication method, API scopes, resource names, and test-account permissions. Never paste live secrets into screenshots or support messages.", "Create and test each connection, then inspect the health and capability state before mapping.", "Map only the fields required for the approved business process. Review sensitive fields and retention policy before synchronizing personal data.", "Run a dry-run with representative, non-sensitive data. Fix required-field and type errors before activation.", "Run a small manual sync and inspect both the run status and resulting catalog rows.", "For approvals, confirm the assigned approver is authorized. Enable Telegram only after configuring the tenant's own bot and verifying a real test message.", "Use the audit view to confirm the operation. Submit deletion requests through governance when data requires review or removal."])]
story += [heading("Signing in and registering", 2), P("The sign-in screen offers Sign in and an account-creation mode. To register, provide email, full name, password, organization name, and organization slug, then choose Create organization. The server enforces required fields and a minimum eight-character password. Registration initializes a tenant organization and owner membership. To return, sign in with the same email and password. The browser keeps an access session locally and uses a protected refresh cookie; use Sign out on shared devices.")]
story.append(figure("login.png", "Figure 1. Tenant sign-in screen captured from the actual local portal. The sample account is synthetic."))

# Overview
story += [heading("2. Overview (/) ", 1), P("Purpose: show the active organization's operational summary. Use this page at the start of a session to check connection counts, synchronization activity, workflows, audit volume, and items needing attention.")]
story.append(table([["Area", "What it means"], ["Active members / connector manifests", "Tenant membership and registered connector definitions visible in the active organization."], ["Connected systems", "Connection records for this organization. A count does not by itself prove a provider is reachable."], ["Sync runs", "Persisted synchronization runs. Open Synchronization for run-level status and record outcomes."], ["Workflows", "Persisted workflow executions. Open Procurement & Approvals to inspect steps and decisions."], ["Audit events", "Recorded tenant operations. Open Team & Permissions for filters and event details."], ["Needs attention", "The dashboard's current attention count. Follow the linked operational page to inspect the source record."]], widths=[1.6*inch, 4.95*inch]))
story += [P("Use Refresh to reload the current summary. Use View business records to open Catalog. The summary is backend-derived and varies by tenant. Empty values are expected for a new workspace; wait for loading to complete before concluding there is no data."), figure("overview.png", "Figure 2. Overview with persisted Local Test Provider operations, a completed workflow, and recent audit activity. These figures are sandbox data.")]

# Connections
story += [heading("3. Connections (/connections)", 1), P("Purpose: add and manage tenant-owned connections to CRM, inventory, vendor, generic protocol, or Local Test Provider resources. Use this page before discovery or synchronization.")]
story += [heading("Create a connection", 2), bullets(["Choose Connect a system.", "Select an available connector card. Native adapters and Generic REST, GraphQL, SOAP/XML, and Local Test Provider are listed according to the current registry.", "Enter the provider endpoint and the credential type requested by the selected adapter. For generic REST, configure the endpoint paths and authentication fields shown in the form.", "Save the connection, then run the verification step. Read each result: configuration, credential storage, DNS/network, TLS, authentication, and API capability checks can have different outcomes.", "Select the synchronization categories and access mode offered by the form, review the summary, and activate only after verification."])]
story.append(P("The Local Test Provider is visibly marked NON-PRODUCTION. It is for sandbox demonstration and has no relationship to a real CRM, IMS, VMS, supplier, or inventory ledger.", "CalloutRCH"))
story.append(figure("connection-setup.png", "Figure 3. Connection setup wizard and provider choices. The displayed test connections are marked non-production; the sample fixture does not represent live SaaS connectivity."))
story += [heading("Connection list fields", 2), table([["Field / action", "Use"], ["Health/status", "Shows the application's recorded connection state. Draft / Needs Check or unknown means verification or health has not been established for that connection."], ["Test", "Starts a connection health or verification check for the selected record."], ["Manage", "Opens the connection detail page."], ["Disconnect", "Revokes or deactivates the tenant-owned connection through the confirmation flow. Disconnecting prevents further provider calls until reconfigured."]], widths=[1.45*inch, 5.1*inch])]
story += [P("Use the search field and health filter to narrow the list. If a provider is unavailable, review the exact endpoint and authentication result. Do not substitute a placeholder URL or a real production endpoint during a demo.")]

# Detail
story += [heading("4. Connection Details (/connections/{id})", 1), P("Purpose: inspect a single integration's health, credential status, capabilities, integration-definition versions, and related synchronization runs.")]
story += [heading("Available actions", 2), bullets(["Review the connection overview and the latest health-check result.", "Store or rotate provider credentials in the displayed authentication form. Credentials are encrypted at rest and are not displayed again after saving.", "Run a health check and read its per-check results. A successful health probe is connectivity evidence, not proof that every resource or write operation works.", "Inspect discovered resources, supported/unsupported operations, schema fields, and active definition versions.", "Review recent runs and errors for this connection. Use Synchronization to start or inspect a run.", "Use disconnect/revoke actions only for the intended disposable connection and after reviewing the confirmation dialog."])]
story.append(P("The tested workflow screen noted that scheduled background polling was not enabled for its connections; the verified user journey used manual runs. Do not infer scheduling from a successful manual synchronization." , "CalloutRCH"))
story.append(figure("connection-details.png", "Figure 4. Connection detail page. The screenshot contains fictional Local Test Provider records; secret values are not shown."))

# Discovery
story += [heading("5. Resource Discovery (/discovery)", 1), P("Purpose: inspect provider resources and their fields before defining mappings. Choose a connection, set a relative metadata endpoint when the provider supports it, and use Run Live Discovery. The page separates supported and unsupported operations and displays fields, types, and relationships when returned by the provider.")]
story += [P("If a provider has no metadata endpoint, use Explicit Resource Definitions only when you have a verified provider schema. Do not mark an operation writable based on guesswork. A zero-resource state means no discovery has been recorded for the selected connection; it is not evidence that the provider has no data."), bullets(["Confirm the selected connection is the intended tenant connection.", "Run live discovery only against the provider's approved sandbox or the Local Test Provider.", "Compare returned field names and data types with the source API documentation.", "Return to Connections or Connection Details to investigate authentication, endpoint, or health errors."])]
story.append(figure("discovery.png", "Figure 5. Resource discovery interface captured from the application. In this workflow fixture the selected connection had no persisted discovery result; the page shows the empty state rather than fabricated capabilities."))

# Mappings
story += [heading("6. Mappings (/mappings)", 1), P("Purpose: define how an external resource becomes a canonical RCH entity. Use mapping versions to inspect, validate, review, and activate a version before synchronization.")]
story.append(table([["Step", "What to do"], ["1. Connection", "Select the tenant connection, external resource, and canonical entity."], ["2. Field mapping", "Pair each source field with a canonical field. Required canonical fields must be supplied."], ["3. Transformations", "Choose an available transformation for the value, such as trimming or type conversion, when supported by the form."], ["4. Validation", "Run the dry-run with a representative sample. Fix missing required fields and type or format errors."], ["5. Review", "Add review notes and approve the mapping when the UI requires approval."], ["6. Activation", "Activate only after the version is valid and required review is complete. Active versions are used by synchronization."]], widths=[1.25*inch, 5.3*inch]))
story += [P("The Existing Mapping Versions table records source resource, canonical entity, version, origin, validation, review, status, and actions. Active means selected for use; it does not mean every provider record will pass validation. Use Open to inspect or load a version and Deactivate to stop using it. Do not activate a mapping that reports validation errors.")]
story.append(figure("mappings.png", "Figure 6. Mapping workflow and version history. The sandbox fixture shows active, validated mappings for customers, sales orders, products, inventory, vendors, and goods receipts."))
story.append(figure("mapping-open.png", "Figure 7. Mapping versions can be opened in the guided workflow. The source fixture has no discovery result for the selected connection, so the page correctly displays zero discovered resources."))
story += [heading("Common mapping errors", 2), bullets(["Required field missing: map an appropriate source field and rerun the dry-run.", "Type or format mismatch: use the required conversion or correct the sample/source value.", "Review required: record the review in the mapping page before activation.", "Wrong resource/entity: return to Step 1 and select the intended resource and canonical entity."])]

# Sync
story += [heading("7. Synchronization (/sync)", 1), P("Purpose: start a manual synchronization and review run and event history. A run is scoped to a connection, mode, external resource, integration operation, and canonical entity.")]
story += [heading("Start and monitor a run", 2), bullets(["Choose the connection and sync mode in Trigger Synchronization Run.", "Enter the provider operation name and external resource, then select the canonical entity.", "Choose Run Synchronization. Wait for the API result; a request accepted is not the same as a completed run.", "Review the run's status, processed/deduplicated/dead-lettered counts, cursor, and correlation ID.", "Use the event status filter to inspect records. Review attempts, replay count, and last error before retrying or replaying an event.", "Dispatch Outbox is an operational action; use it only when your administrator has confirmed the queue target and retry implications."])]
story.append(table([["Status", "Interpretation"], ["completed", "Run processing finished successfully. Confirm canonical results in Catalog."], ["partial_failure / failed", "Some or all records failed. Inspect event errors and fix the cause before replay."], ["processed", "This event was applied to the canonical model."], ["dead_lettered", "Processing exhausted or was blocked; operator review is needed before replay."], ["deduplicated", "The event was recognized as already applied; verify the existing canonical record rather than expecting a second record."]], widths=[1.45*inch, 5.1*inch]))
story.append(P("Scheduled polling is not configured in the verified tenant workflow. Use manual runs unless your RCH administrator has separately configured and verified the scheduler, checkpoints, and provider rate limits.", "CalloutRCH"))
story.append(figure("synchronization.png", "Figure 8. Synchronization history shows completed sandbox runs and per-record event status. The identifiers and records are fictional."))

# Catalog
story += [heading("8. Catalog (/catalog)", 1), P("Purpose: inspect canonical business records after import or supported operator entry. Use the tabs to view customers, contacts, products, inventory locations and balances, vendors, sales orders, purchase orders, purchase-order lines, goods receipts, and receipt lines.")]
story += [P("Filter canonical records to find rows. The Create customer form is available to users with Operator, Admin, or Owner role. Other catalog rows generally arrive through synchronization or workflow processing. A row in Catalog is RCH's canonical record; it is not a guarantee that the source provider has been updated.")]
story.append(figure("catalog.png", "Figure 9. Canonical customer record synchronized from the Local Test Provider. The sample contains fictional data."))

# Workflows
story += [heading("9. Workflows (/workflows)", 1), P("Purpose: start and monitor the order-to-procurement workflow using canonical sales orders, inventory connections, procurement connections, and an authorized approver.")]
story += [heading("Start an order-to-procurement workflow", 2), bullets(["Select the canonical sales order.", "Choose the inventory (IMS) connection and procurement (VMS/ERP) connection.", "Assign an authorized approver. If Telegram is used, the approver must have linked their Telegram account to the tenant.", "Confirm the selected targets are the intended sandbox connections. Production adapters may be read-only; the UI labels the Local Test Provider as non-production.", "Start the workflow and monitor its steps. The procurement proposal remains subject to the approval gate.", "The authorized approver approves or rejects through the supported Tenant Portal or configured Telegram callback. Review the resulting persisted workflow status and audit record.", "After approval, synchronize the goods receipt and verify inventory before considering fulfillment complete."])]
story.append(table([["Workflow state", "Meaning"], ["awaiting_approval", "A proposal is waiting at the human approval gate. No approval has been recorded yet."], ["awaiting_receipt", "Approval allowed the sandbox procurement step; receipt processing remains outstanding."], ["completed", "All configured workflow steps completed. Inspect step history and canonical inventory to confirm the final business state."], ["failed / uncertain", "A provider or processing step did not reach a safely confirmed outcome. Reconcile before retrying external writes."]], widths=[1.5*inch, 5.05*inch]))
story.append(P("The order selector and execution history show current tenant data. The UI does not guarantee every provider has safe write capabilities. Never use a live vendor endpoint for a demo or create a real purchase unless the organization has explicitly approved that operation.", "CalloutRCH"))
story.append(figure("workflows.png", "Figure 10. Completed SO-RCH-001 workflow in the non-production Local Test Provider. The screen shows the test-provider guardrail and persisted step statuses."))

story += [heading("SO-RCH-001 demonstration", 2), P("The verified sandbox scenario used fictional Acme Industrial Ltd. and SKU VALVE-42. CRM supplied a sales order for 10 units. The IMS fixture reported 3 available units. The shortage calculation is max(10 - 3, 0) = 7 units. The workflow reserved the available stock, created a procurement proposal for the shortage, waited for an authorized approval, issued a sandbox purchase-order operation, processed a goods receipt for the seven-unit shortage, and rechecked inventory. Database assertions confirmed the order, workflow, goods receipt, purchase-order reference, reservations, and final inventory state.")]
story.append(P("Telegram calls in this regression were mocked. No message was delivered to a real Telegram recipient and no live bot approval callback was received. Do not interpret the green test workflow as live external-provider validation.", "CalloutRCH"))

# Identity + stock
story += [heading("10. Identity Review (/identity-review)", 1), P("Purpose: triage possible duplicate or ambiguous identities across imported customer, contact, vendor, or product records. Search by name, email, or ID, and filter by entity, status, and source system. Select a queue row to compare details. Available review decisions depend on the selected ambiguity and permissions; the page also exposes advanced external-record-link management for operators.")]
story += [P("An empty queue means no open review item was returned for the active filters. It does not mean that all provider identities have been globally reconciled. Record a reason when manually linking or unlinking external identities, then confirm the updated status and audit event.")]
story.append(figure("identity-review.png", "Figure 11. Identity review queue with no potential duplicates in the sandbox fixture."))
story += [heading("11. Stock Policies (/stock-policies)", 1), P("Purpose: configure field ownership/source-of-truth rules and review conflicts when incoming systems disagree. The page presents resolution strategies, authoritative source choices, active ownership policies, and the source-of-truth conflict queue.")]
story += [P("Select a strategy appropriate to the organization's data ownership, select an authoritative connection when required, and use Save Ownership Policy. Check the resulting policy list. Conflicts should be resolved explicitly; a policy should not silently give an unapproved provider authority over financial, inventory, or customer fields.")]
story.append(figure("stock-policies.png", "Figure 12. Ownership policy controls and an empty conflict queue. This screenshot does not imply a policy has been saved."))

# Telegram
story += [heading("12. Telegram (/telegram)", 1), P("Purpose: configure a tenant-owned Bring Your Own Bot integration for notifications and supported approval callbacks. The bot token is encrypted by the backend and the UI should not display it again after saving.")]
story += [heading("Configuration and approval flow", 2), bullets(["Obtain a dedicated test bot from Telegram's BotFather and use only that bot for the staging tenant.", "Enter the token in the tenant's Telegram configuration form. The backend validates the token with Telegram before saving the connection.", "Configure the recipient/chat using the available chat discovery and verification flow.", "Enable only the notification preferences the tenant wants. Examples shown in the UI include connection health, synchronization outcomes, inventory shortage, procurement approval, and workflow completion.", "Link the approver's RCH user account to their Telegram account using the displayed account-link flow.", "Send a test notification, then verify receipt in the intended Telegram chat. A successful API response alone does not prove the intended person received it.", "For approval, confirm the approver is authorized, then verify that the callback updates the matching workflow and is written to audit history."])]
story.append(P("Mock transport is for automated tests only. A mock response is not a real Telegram message. The captured test tenant had an invalid demonstration bot token and displayed a Telegram error. No live bot credential or recipient was available during this guide run; live notification delivery and live callback approval remain unverified.", "CalloutRCH"))
story.append(figure("telegram.png", "Figure 13. Telegram settings from a sandbox tenant. The visible error is from a synthetic invalid bot token; it is not a live Telegram message or successful delivery."))

# Audit + Governance
story += [heading("13. Audit, team, governance, and deletion requests (/audit)", 1), P("Purpose: manage tenant membership, data minimization policies, collected-data visibility, deletion requests, and activity history. This route currently combines these administration functions.")]
story += [heading("Team and governance", 2), bullets(["Organization Members lists tenant users and roles. Add Member creates or assigns a membership according to the form's role and password requirements.", "Data Governance & Minimization Policies sets entity type, excluded sensitive fields, retention days, audit retention, and AI processing authorization where shown. Set only an approved policy.", "Collected Data & Historical ML Readiness displays provider, connection, resource, external identifier, canonical entity, history, purpose, quality status, retention, and eligible actions. Review lineage and quality before any export or analytical use.", "Audit Events can be filtered by operation and result. Inspect correlation IDs and redacted details to connect an event to its persisted operation."])]
story += [heading("Create and track a deletion request", 2), bullets(["Choose a scope supported by the form: an individual entity, a connection, or tenant canonical data.", "Provide the entity type/identifier or connection when the chosen scope requires it.", "Enter a clear reason and select Submit Deletion Ticket.", "Track the ticket reference and lifecycle status in the ticket table. Requests are reviewed by the platform process; submitting a ticket does not execute deletion.", "Confirm the resulting submission event appears in the audit history. Do not submit a real customer's request as a test."])]
story.append(table([["Status", "What to expect"], ["pending", "Waiting for authorized platform review."], ["approved / rejected", "A reviewer recorded a decision. Read the review note and any permitted next steps."], ["completed / failed", "Execution completed or failed and should include a summary or error. Confirm audit history and the tenant-visible status."]], widths=[1.45*inch, 5.1*inch]))
story.append(figure("audit-deletion.png", "Figure 14. Audit and governance screen with collected-data rows, one pending sandbox deletion request, and persisted workflow/integration events. The request is not executed."))

story += [heading("14. Security and data handling", 1), bullets(["Use a separate sandbox tenant and test credentials for demonstrations. The Local Test Provider is explicitly non-production.", "Never share passwords, bot tokens, API keys, refresh cookies, or encryption keys in screenshots, email, or the audit detail field.", "Store only the fields needed for the workflow. Exclude or mask sensitive values according to tenant policy and contract.", "Confirm the active organization before creating a connection, mapping, run, or governance request.", "Use roles deliberately. Owners and administrators can perform more configuration and governance actions; workflow approval must be authorized for that tenant.", "Treat correlation IDs and audit history as diagnostic references, not as proof of external delivery.", "Submit an export or deletion request through the governed workflow rather than manually deleting database records."])]

story += [heading("15. Troubleshooting", 1), table([["Symptom", "Checks and next step"], ["Connection is Draft / Needs Check", "Open Manage, verify the base URL and credential type, run Test/health check, and read each check result. Correct errors before discovery."], ["Provider endpoint rejected", "Remove placeholder hostnames. Use the approved provider sandbox URL. Local Test Provider endpoints are permitted only in the non-production environment."], ["Discovery shows zero resources", "Confirm the selected connection, credentials, and relative metadata path. Run live discovery or use a verified explicit definition if the provider has no metadata endpoint."], ["Mapping dry-run fails", "Read the invalid field, required-field list, and expected type. Correct source/transform rules and retest before activation."], ["Sync run fails or is partial", "Open the run and failed events. Review attempts, error, and DLQ count. Fix the provider or mapping issue before replay; avoid repeated replay while a cause remains."], ["Catalog row is absent", "Check that a mapping is active and valid, then check run/event status and tenant context. A failed run should not be presented as a successful import."], ["Workflow awaits approval", "Confirm the assigned approver and approval channel. Do not create a second workflow as a substitute. Check workflow history and the approval event."], ["Telegram says not configured or error", "Check tenant bot token, verified chat/recipient, webhook/public HTTPS configuration, linked approver identity, and preference settings. A mock test is not live delivery."], ["Deletion request is pending", "Use its ticket reference and status. Tenant operators submit requests; they do not execute platform-reviewed deletion."], ["Dashboard stays loading", "Check API availability, browser network errors, active session, and selected organization. Refresh after a successful login. Contact the administrator with a redacted correlation ID."]], widths=[1.65*inch, 4.9*inch])]

story += [heading("16. Frequently asked questions", 1), heading("Does connecting Local Test Provider mean Salesforce, SAP, or Odoo is connected?", 2), P("No. The Local Test Provider is a non-production simulator. A real provider requires its own supported endpoint, tenant credentials, permissions, and verified read/write behavior."), heading("Does a successful connection test prove a procurement write is safe?", 2), P("No. A health check and read capability do not establish a write capability. The application uses adapter write guardrails. The demonstrated procurement write was to a sandbox provider only."), heading("Will the automated Telegram test send me a message?", 2), P("No. The completed regression used a mock transport. Live delivery requires a dedicated bot, HTTPS staging API, configured recipient, and direct confirmation that the intended recipient received the message."), heading("Can synchronization run on a schedule?", 2), P("The backend includes scheduler and checkpoint mechanisms, but the verified tenant journey used manual synchronization and the connection screen indicated scheduled polling was not enabled. Ask your RCH administrator to configure and verify scheduling before relying on it."), heading("Does submitting a deletion request delete data immediately?", 2), P("No. It creates a request for platform review. The tenant page shows lifecycle status; only an authorized review/execution path can carry out deletion."), heading("Can I use every listed integration adapter?", 2), P("The connection wizard lists adapter types, but real provider coverage depends on the provider version, account, resource, endpoint, scopes, and adapter capability. Verify the exact operation in the provider sandbox before production use." )]

story += [heading("17. SO-RCH-001 walkthrough recap", 1), P("Use this short sequence when rehearsing the supported Local Test Provider demonstration:")]
story += [bullets(["Connect the CRM, IMS, and VMS test resources. Confirm each is visibly labeled non-production.", "Discover fields, configure mappings, run valid dry-runs, complete any required review, and activate the correct versions.", "Synchronize the customer, sales order, order line, product, inventory, vendor, and receipt resources needed for the scenario.", "Verify SO-RCH-001 requests 10 VALVE-42 units and the IMS reports 3 available, producing a shortage of 7.", "Start procurement coordination, inspect the proposal, and wait for an authorized approval.", "For the automated regression only, Telegram transport was mocked; a real client demo needs a real bot test and recipient receipt verification.", "After sandbox approval, process the test receipt, confirm inventory and workflow completion, then inspect the Catalog, Synchronization, Workflows, Audit, and Super Admin views."])]
story.append(figure("workflows.png", "Figure 15. The persisted SO-RCH-001 execution and non-production write guardrail. The actual record details are sandbox data."))

story += [heading("18. Final client onboarding checklist", 1), bullets(["Tenant owner can sign in and sees the intended organization.", "Connection endpoint and authentication are approved and verified in a provider sandbox.", "Required resources and capabilities are discovered and reviewed.", "Mappings have valid dry-runs, required approvals, and active versions.", "Manual synchronization yields completed runs and visible canonical records.", "Dashboard and audit entries match persisted operations.", "Workflow approver is authorized and the business proposal is reviewed before approval.", "Telegram test uses a dedicated bot; real delivery is confirmed by the intended recipient.", "Governance exclusions, retention, and deletion-ticket ownership are understood.", "Production actions are tested separately in an approved staging environment, never inferred from Local Test Provider results."])]
story += [Spacer(1, 8), P("Document status: accurate to the tested local application on 30 November 2026. External provider and live Telegram capabilities are not asserted by this guide.", "CalloutRCH")]


doc = GuideDoc(str(OUTPUT))
doc.multiBuild(story)
print(OUTPUT)

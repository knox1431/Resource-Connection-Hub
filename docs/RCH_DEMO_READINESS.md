# Demo readiness

**Status: READY WITH LIMITS for Local Test Provider demonstration. NOT production readiness.**

Verified in a browser against isolated disposable data: tenant registration, connection verification, discovery, mapping/dry-run/activation, sync, a 10-versus-3 inventory shortage, assigned human approval, sandbox PO state, audit, Super Admin route navigation, and persistent alert state.

Required setup: API with current migrations, both split portals, Local Test Provider, isolated test tenant, linked fictional active supplier, and authorized approver. Use [RCH_DEMO_TEST_DATA.md](RCH_DEMO_TEST_DATA.md) and [RCH_LIVE_DEMO_SCRIPT.md](RCH_LIVE_DEMO_SCRIPT.md).

Not part of this demo: external CRM/IMS/VMS writes, real supplier order submission, goods shipment/receipt, live Telegram delivery, production data, or destructive governance operations. Browser checks do not replace a staging rehearsal. Automated results are listed separately in [AUTOMATED_TEST_RESULTS.md](AUTOMATED_TEST_RESULTS.md).

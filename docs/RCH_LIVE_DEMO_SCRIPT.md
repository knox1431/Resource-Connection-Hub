# Live demo script — Local Test Provider

Use a disposable test tenant and isolated provider. This walkthrough demonstrates recorded coordination only; it does not order from a real supplier or fulfill goods.

1. Register/open the disposable organization and connect **Local Test Provider** with its test endpoint and key.
2. Verify the connection, then open Discovery and load the provider resources/fields.
3. Create the sales-order mapping. Run the dry-run, review the result, then activate the same mapping version.
4. Run synchronization. Show processed, deduplicated, and dead-letter counts from the returned result.
5. Open the imported order requiring 10 units and inventory with 3 available. Show the computed shortage of 7.
6. Start the coordination workflow. Select an authorized approver and review the proposed supplier from linked active supplier records.
7. Explain that approval authorizes the sandbox provider action. Confirm only in the disposable environment; show the resulting sandbox PO and workflow state.
8. Open Audit and show the persisted workflow/procurement events. In Super Admin, show page ownership and platform alert review if part of the prepared fixture.

Reset only disposable demo data using the documented local test setup. Never point this script at production or a real supplier endpoint.

# Approval Engine for Odoo

[![CI](https://github.com/AJawaher/odoo-approval-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/AJawaher/odoo-approval-engine/actions/workflows/ci.yml)
![Odoo](https://img.shields.io/badge/Odoo-19.0-714B67)
![License](https://img.shields.io/badge/license-LGPL--3-blue)

A no-code, multi-level approval engine for Odoo 19. An administrator chooses a document model and one of its buttons. For example, **Confirm** on sales orders (`sale.order` / `action_confirm`), purchase orders (`purchase.order` / `button_confirm`) or invoices (`account.move` / `action_post`). When a user clicks that button on a document that matches the rule, Odoo creates an approval request instead of running the button. Once the last level approves, the button runs automatically on behalf of the requester.

The module (`aj_approval_engine`) depends only on `mail`, so it can guard any model.

## Contents

- [Features](#features)
- [How it works](#how-it-works)
- [Walkthrough](#walkthrough)
- [Training videos and user guide](#training-videos-and-user-guide)
- [Configuration examples](#configuration-examples)
- [Security design](#security-design)
- [Installation](#installation)
- [Running the tests](#running-the-tests)
- [Translations](#translations)
- [Technical details](#technical-details)
- [Changelog](#changelog)
- [Author](#author)
- [License](#license)

## Features

- **Any model, any button.** A rule names a document model and the technical name of the button method to guard. Rules are created and edited in the UI, with no code and no module upgrade.
- **Filters.** **Applies To** limits a rule to matching documents (for example `amount_total > 10000`). Other documents go through without approval.
- **Ordered levels with conditions.** Each level has its own **Required When** filter, so a level can apply only above a threshold (for example, a Finance Director for orders above 50,000).
- **Three ways to choose approvers:** specific users, the members of a group, or a user field of the document (salesperson, buyer, and so on). Only active internal users are kept as approvers.
- **"Any approver" or "All approvers"** mode per level.
- **Activities.** Each current approver gets a To-Do activity titled *Approve &lt;document&gt; (&lt;level&gt;)*, written in that approver's language.
- **Automatic execution.** After the final approval, the guarded button runs as the requester, with the requester's language, time zone and company. You can turn this off per rule (**Run the Button After Approval**).
- **Reject with a reason, cancel, resubmit.** A rejection needs a reason, which is posted on the request and on the document. Clicking the button again starts a new request.
- **Chatter traces** on the document: request created, fully approved, rejected, cancelled, or superseded.
- **Separation of duties.** By default, requesters cannot approve their own requests (**Allow Self Approval** turns this off).
- **Record rules and multi-company support.** Users see only the requests they made or must approve. Rules can be limited to one company.
- **French and Arabic translations**, with right-to-left layout in Arabic.
- **95 automated tests** (100% line coverage), run in GitHub Actions.

## How it works

```mermaid
sequenceDiagram
    actor R as Requester
    participant D as Document (e.g. sale.order)
    participant E as Approval Engine
    actor A as Approvers (level 1..n)

    R->>D: clicks the guarded button (Confirm)
    D->>E: guard intercepts the method call
    E->>E: rule filter and level conditions match?
    alt no approval needed, or a valid approval exists
        E->>D: run the original method
    else approval needed
        E-->>R: "Approval required" notification
        E->>A: approval request + To-Do activity (level 1)
        A->>E: Approve (level by level) or Reject (with reason)
        E->>D: chatter: requested / approved / rejected
        E->>D: after the last level, run the button as the requester
    end
```

1. When the rule is saved, the engine wraps the button method of the target model in a guard.
2. When an internal user calls the method, the guard reads the active rules for that model and method. It runs the original method for records that need no approval, or that already have a valid approval. For the other records, it creates an approval request (or reports the one that is already pending).
3. Each level of the request copies its approvers and mode when the request is created, so later changes to the rule don't affect requests already in progress.
4. When the last level approves, the request is **Approved**. If the rule runs the button automatically, it runs once as the requester. Otherwise the requester clicks the button again.

## Walkthrough

The screenshots below come from a demo database with `sale_management` installed. They follow one rule, **Large sales orders**, on `sale.order` / `action_confirm`:

- The filter is `amount_total > 10000`.
- Level 1, **Sales Manager**, applies to every matching order.
- Level 2, **Finance Director**, applies only when `amount_total > 50000`.

The users and partners are fictitious demo data. **Red** marks what this module adds. **Blue** marks standard Odoo elements, for context.

### 1. Configure a rule

Go to **Approval Flows › Configuration › Approval Rules** (available to the **Administrator** role of **Approval Flows**). Fill in **Document Model**, **Guarded Button** and the **Applies To** filter (1), then add the levels in the **Approval Levels** tab (2). Each level has an **Approver Type**, an **Approval Mode** and an optional condition. In the screenshot, the level condition is shown in the optional **Condition** column.

![Approval rule form "Large sales orders" on Sales Order / action_confirm, with an amount filter and two approval levels](aj_approval_engine/static/description/screenshots/01-rule-form.png)

To find a button's technical name, turn on developer mode and hover over the button. When no model is selected yet, the form lists the common buttons.

### 2. The guarded button creates a request

A salesperson clicks **Confirm** (1) on a quotation of 68,400. The order stays a quotation, and an **Approval required** notification (2) shows the request reference and who it was sent to. The order's chatter records *Approval requested: APR/2026/0005 (Large sales orders)*. If someone clicks again while the request is pending, Odoo shows that the order is still waiting, at which level, and creates no duplicate.

![Sales quotation after clicking Confirm: an "Approval required" notification and the request logged in the chatter](aj_approval_engine/static/description/screenshots/02-confirm-approval-required.png)

### 3. Approvers see what is waiting for them

**Approval Flows › To Approve** lists the pending requests where the current user is a current approver (filter **To Approve**, 1). **My Requests** lists the user's own requests. **All Requests** is reserved for administrators.

![To Approve list of the Sales Manager: five pending requests on sales orders, with their current level and approvers](aj_approval_engine/static/description/screenshots/03-to-approve-list.png)

### 4. The request and its levels

The request shows the document, the rule, the requester, the current level and the current approvers. Only a current approver sees **Approve** and **Reject** (1). The **Levels** tab (2) shows the progress of each level. Here the Sales Manager has approved, and the order needs the Finance Director because it is above 50,000. **Document** (3) opens the sales order.

![Approval request APR/2026/0005 seen by the Finance Director: Approve and Reject buttons, level 1 approved, level 2 to approve](aj_approval_engine/static/description/screenshots/04-request-form-levels.png)

### 5. Approvers are notified through activities

Each approver of the current level gets a To-Do activity on the request (1), which also appears in the activity menu (2). When the approver approves, the activity is marked as done. When the level completes, or the request is rejected or cancelled, the remaining activities are removed. Then the next level's approvers get their activities.

![Planned activity "Approve S00026 (Finance Director)" for the approver, and the activity counter in the top bar](aj_approval_engine/static/description/screenshots/05-approver-activity.png)

### 6. Reject with a reason

**Reject** opens a dialog where the reason is required. The request becomes **Rejected**, the remaining levels are cancelled, and the reason is posted on the request (the requester is notified) and on the document's chatter. The requester can fix the document and click the button again, which creates a new request. The requester can also withdraw a pending request with **Cancel Request**.

![Reject dialog for request APR/2026/0002 with a mandatory reason](aj_approval_engine/static/description/screenshots/06-reject-dialog.png)

### 7. Final approval runs the button

When the Finance Director approves, the request is fully approved, and **Confirm** runs automatically as the salesperson who asked. The order's chatter shows the approval trail (1), followed by *Quotation confirmed* (status **Quotation → Sales Order**) under the requester's name.

![Sales order chatter after approval: approval requested, fully approved, then the quotation confirmed by the requester](aj_approval_engine/static/description/screenshots/07-order-chatter-after-approval.png)

If the automatic run fails, for example because of a missing mandatory field, the approval is kept and the error is posted on the request, so the requester can fix the document and click the button again.

## Training videos and user guide

Short videos with an English voice-over and subtitles, and a user guide, attached to the
[19.0.1.0 release](https://github.com/AJawaher/odoo-approval-engine/releases/tag/v19.0.1.0):

| Video | Length | What it shows |
|---|---|---|
| [1. Configure a rule](https://github.com/AJawaher/odoo-approval-engine/releases/download/v19.0.1.0/01-configure-rule.mp4) | 1:58 | A two-level rule on Sales Order / Confirm for totals over 10,000 |
| [2. Request on Confirm](https://github.com/AJawaher/odoo-approval-engine/releases/download/v19.0.1.0/02-request-on-confirm.mp4) | 1:04 | Confirm creates an approval request instead; the order stays a quotation |
| [3. Approve the levels](https://github.com/AJawaher/odoo-approval-engine/releases/download/v19.0.1.0/03-approve-levels.mp4) | 1:28 | Both approvers approve and the order is confirmed automatically |
| [4. Reject with a reason](https://github.com/AJawaher/odoo-approval-engine/releases/download/v19.0.1.0/04-reject-with-reason.mp4) | 1:08 | A rejection with a required reason, shown to the requester |

**User guide (PDF, 26 pages):** [approval-engine-user-guide.pdf](https://github.com/AJawaher/odoo-approval-engine/releases/download/v19.0.1.0/approval-engine-user-guide.pdf)

## Configuration examples

| Document | Model | Guarded Button | Example **Applies To** filter |
|---|---|---|---|
| Sales order | `sale.order` | `action_confirm` | `[("amount_total", ">", 10000)]` |
| Purchase order | `purchase.order` | `button_confirm` | `[("amount_total", ">", 5000)]` |
| Vendor bill / refund | `account.move` | `action_post` | `[("move_type", "in", ["in_invoice", "in_refund"]), ("amount_total", ">", 2000)]` |
| Delivery order | `stock.picking` | `button_validate` | `[("picking_type_code", "=", "outgoing")]` |
| Archive a company contact | `res.partner` | `action_archive` | `[("is_company", "=", True)]` |

Typical level setups:

- **Manager, then finance above a threshold:** level 1 with specific users; level 2 with **Required When** `[("amount_total", ">", 50000)]`.
- **The document's own responsible:** approver type **User on the document** with `user_id` (the salesperson on a sales order, or the buyer on a purchase order).
- **A team:** approver type **Members of a group** (for example *Purchase / Administrator*), mode **Any approver** (the first approval is enough) or **All approvers** (everyone must approve).

Filters can use `uid`, `user`, `datetime`, `relativedelta` and `context_today()`.

## Security design

- **No client-controlled bypass.** No context key skips the guard, because the context comes from the client. A regression test checks this.
- **Who is guarded.** Approvals cover what internal users decide. Superuser code (`sudo()`, scheduled actions) and portal or public users are not guarded. For example, a customer who signs or pays a quotation online still confirms it through the standard flow.
- **One approval, one run.** When the button has run, the request is marked **Executed**. The next click needs a new approval.
- **Re-checked when the document changes.** At each click, the rule filter and the level conditions are evaluated again on the current document:
  - If the document now needs levels that the existing request does not cover (for example, the amount rose above the Finance Director's threshold), that request is cancelled as superseded, and a new one is created.
  - If the document no longer needs approval and goes through, its pending request is cancelled. It can no longer be approved or run the button later.
- **Dialogs keep the approval.** If the button opens a dialog instead of finishing (for example the backorder wizard of a transfer), the approval stays valid until the dialog calls the button again and it completes.
- **Runs as the requester, not the approver.** The automatic run uses the requester's user, language, time zone and company (the request's company if the requester has access to it). The approver's rights, companies and context are not used.
- **Separation of duties.** By default, a requester cannot approve their own request and is removed from the approvers. If a level would have no approver left, the button click is refused with a message asking for the rule to be updated.
- **Add-only patching, safe across workers and rollbacks.** Guards are installed when the registry loads, for every rule (archived ones included). Creating a rule, or changing its model, button or active flag, adds the guard in the current worker and tells the other workers to reload. Guards are never removed at runtime: the guard reads the active rules from the database at each call, so a guard without an active rule does nothing. This also means a rolled-back change can never leave an active rule without its guard.
- **Only real buttons can be guarded.** Private methods (`_...`), ORM methods of `BaseModel` and methods of `mail.thread` / `mail.activity.mixin` are refused, except `action_archive` and `action_unarchive`. Transient, abstract and the engine's own models are refused too, and the method must exist on the model.
- **Access rights.** Internal users have read-only access to rules and requests, and act only through the **Approve**, **Reject** and **Cancel Request** buttons, which check who is calling. Only the guard creates requests. Administrators manage rules. A rule that already has requests cannot be deleted: archive it instead.
- **Record rules.** Users see the requests they made or where they are an approver at any level. **Approval Flows** administrators see all requests. Requests and rules follow multi-company rules. A rule without a company applies to every company.

## Installation

1. Requirements: Odoo **19.0** (Community or Enterprise). The module needs no extra Python package and no system dependency, only the `mail` module.
2. Clone this repository and add its root folder to your `addons_path`, or copy the `aj_approval_engine` folder into an existing addons folder.
3. Restart Odoo, update the apps list, and install **Approval Engine**, or install it from the command line:

   ```bash
   odoo-bin -c <config> -d <db> -i aj_approval_engine
   ```

4. Give the **Administrator** role of **Approval Flows** (**Settings › Users**, *Productivity* section) to the users who configure rules. The default administrator gets it at installation.
5. Create your rules in **Approval Flows › Configuration › Approval Rules**.

The guarded models come from their own modules (for example `sale`, `purchase`, `account` or `stock`). Install the modules whose buttons you want to guard.

## Running the tests

The module has 95 tests (`aj_approval_engine/tests/`, tagged `post_install`) covering the workflow, security and multi-company rules, the method patching, the UI actions and regressions, with 100% line coverage. They guard `res.partner` / `action_archive`, which exists in every database, so the tests need no other application.

```bash
odoo-bin -d <db> -i aj_approval_engine --test-tags /aj_approval_engine --stop-after-init
```

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs `ruff check` and the same test suite against Odoo 19.0 and PostgreSQL 16 on every push and pull request.

## Translations

The module ships with French (`i18n/fr.po`) and Arabic (`i18n/ar.po`) translations, plus the template `i18n/aj_approval_engine.pot`. Rule and level names are translatable fields, so each user reads them in their own language. Activity titles are written in each approver's language when the activity is created.

![Approval request in Arabic with right-to-left layout: Approve and Reject buttons, translated rule and level names, levels tab](aj_approval_engine/static/description/screenshots/08-arabic-rtl-request.png)

## Technical details

| Model | Type | Purpose |
|---|---|---|
| `approval.engine.rule` | new | Model, guarded button, filter, options, levels. Installs the guards. |
| `approval.engine.level` | new | Ordered level: approver type, users / group / user field, mode, condition. |
| `approval.engine.request` | new (`mail.thread`, `mail.activity.mixin`) | One request per document and rule: state, current level and approvers, executed flag. |
| `approval.engine.request.line` | new | A level within a request, with approvers and mode copied when the request is created. |
| `approval.engine.reject.wizard` | transient | Asks for the rejection reason. |

- **Menus:** **Approval Flows** › **To Approve**, **My Requests**, **All Requests** (administrators), **Configuration › Approval Rules** (administrators).
- **Security:** group `aj_approval_engine.group_approval_manager` (**Administrator**, under the **Approval Flows** privilege); access rules in `security/ir.model.access.csv`; record rules and multi-company rules in `security/approval_security.xml`.
- **Sequence:** requests are numbered `APR/<year>/0001`, `APR/<year>/0002`, and so on.
- **Notifications:** To-Do activities (`mail.mail_activity_data_todo`) for approvers. The requester follows the request and gets a message on full approval and on rejection. Each step is logged as a note on the document.
- **No controllers, no reports, no scheduled actions.** The module does not change any existing view.
- **Mixed selections:** when a button runs on several records, the records that need no approval are processed and the others wait for their requests.

## Changelog

- **19.0.1.0.0**: first release.

## Author

**Jawaher Amara**, Senior Odoo Developer: [LinkedIn](https://www.linkedin.com/in/jawaher-amara-25aa5b112) · [GitHub](https://github.com/AJawaher). Open to Odoo development and consulting work.

## License

[LGPL-3](LICENSE). See the `LICENSE` file for the full text.

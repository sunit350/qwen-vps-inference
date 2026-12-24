# Inference Workbench

Open `/dashboard` on your gateway origin. The dashboard uses the existing gateway session cookie. Accounts requested from the sign-in screen appear in the administrator's pending approvals.

## User views

- **Usage** shows actual, reserved, and charged tokens as separate values alongside quotas and request history. Date inputs use browser-local time and send timezone-aware bounds. The end of the range is exclusive. Missing telemetry is labeled unavailable.
- **Inference** lists the enabled models your session may use. An OpenAI key is supplied for one request and the field clears on submission.
- **Experiments** saves local model plans, runs or cancels them, and shows grouped charts alongside the underlying trial table. Prompts and expected text are entered at run time.

## Administrator views

- **Model registry** syncs llama.cpp discovery and changes enablement, context limits, and output caps.
- **Users and quotas** filters account status, approves or rejects registrations, suspends or reactivates users, and edits workload limits and model allowlists. The Usage action opens the selected user's usage scope. Administrators can also select platform-wide usage.
- **Audit log** pages through account, quota, key revocation, and registry events. Model entries show provider and model ID. Registry sync entries record the size of the discovered inventory.

The interface is bundled with the FastAPI image. Its JavaScript and CSS are served from the same origin. The gateway API enforces session ownership and administrator permissions.

## Public demo sign-in

Set `DEMO_ACCOUNT_EMAIL` in the Compose environment to the email address of an
existing, approved regular user to enable **Try demo** on the dashboard login page.
Leave it unset to hide the button and disable new public sign-ins. Keep this
account dedicated to demo use. All visitors share its model access and quota,
which administrators can change under **Users and quotas**. Suspending the account
also ends access for existing demo sessions.

The button signs visitors in without publishing the account password. Demo
sessions can sign out individually. Password changes, signing out all sessions,
and listing, creating, or revoking personal API keys are blocked.

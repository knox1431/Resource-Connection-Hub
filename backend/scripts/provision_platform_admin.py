"""Safe CLI for provisioning or promoting a platform-level Super Admin.

Usage:
  python -m scripts.provision_platform_admin --email admin@oswarteck.com --password <secret> --full-name "Platform Admin"
Or via environment variables:
  RCH_PLATFORM_ADMIN_EMAIL, RCH_PLATFORM_ADMIN_PASSWORD, RCH_PLATFORM_ADMIN_NAME
"""
from __future__ import annotations

import argparse
import os
import sys

from sqlalchemy import select

from app.core.database import get_session_factory
from app.core.security import hash_password
from app.modules.identity.models import Organization, Membership, User


def provision_platform_admin(
    *,
    email: str,
    password: str | None = None,
    full_name: str = "Platform Administrator",
) -> None:
    clean_email = email.strip().lower()
    if not clean_email:
        raise ValueError("Email is required.")

    SessionLocal = get_session_factory()
    with SessionLocal() as db:
        user = db.execute(select(User).where(User.email == clean_email)).scalar_one_or_none()
        if user is None:
            if not password or len(password) < 8:
                raise ValueError("Password (min 8 chars) is required when creating a new platform admin user.")
            user = User(
                email=clean_email,
                full_name=full_name,
                password_hash=hash_password(password),
                is_active=True,
                is_platform_admin=True,
            )
            db.add(user)
            db.flush()
            # Ensure a default platform home organization exists so standard JWT login succeeds
            org = db.execute(select(Organization).where(Organization.slug == "rch-platform")).scalar_one_or_none()
            if org is None:
                org = Organization(name="RCH Platform Operations", slug="rch-platform", is_active=True)
                db.add(org)
                db.flush()
            db.add(Membership(organization_id=org.id, user_id=user.id, role="owner", is_active=True))
            print(f"Created platform admin '{clean_email}' (id={user.id}).")
        else:
            user.is_platform_admin = True
            user.is_active = True
            if password and len(password) >= 8:
                user.password_hash = hash_password(password)
            print(f"Promoted existing user '{clean_email}' (id={user.id}) to platform admin.")
        db.commit()


def main() -> int:
    parser = argparse.ArgumentParser(description="Provision or promote an RCH Platform Super Admin.")
    parser.add_argument("--email", default=os.environ.get("RCH_PLATFORM_ADMIN_EMAIL", ""))
    parser.add_argument("--password", default=os.environ.get("RCH_PLATFORM_ADMIN_PASSWORD"))
    parser.add_argument("--full-name", default=os.environ.get("RCH_PLATFORM_ADMIN_NAME", "Platform Administrator"))
    args = parser.parse_args()
    if not args.email:
        print("Error: --email or RCH_PLATFORM_ADMIN_EMAIL is required.", file=sys.stderr)
        return 1
    provision_platform_admin(email=args.email, password=args.password, full_name=args.full_name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

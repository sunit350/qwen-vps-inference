from datetime import datetime, timezone
from getpass import getpass

from email_validator import validate_email, EmailNotValidError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from database.connection import SessionLocal
from database.models import User, UserRole, UserStatus, UserLimit
from gateway.security.passwords import hash_password


def create_admin():
    print("\n=== LLM Platform Admin Setup ===\n")

    email = input("Admin email: ").strip()

    try:
        email = validate_email(
            email,
            check_deliverability=False,
        ).normalized.lower()
    except EmailNotValidError:
        print("Invalid email address.")
        return

    full_name = input("Full name: ").strip()

    if not full_name or len(full_name) > 150:
        print("Full name must contain 1-150 characters.")
        return

    password = getpass("Password: ")
    confirmation = getpass("Confirm password: ")

    if password != confirmation:
        print("Passwords do not match.")
        return

    if not 12 <= len(password) <= 128:
        print("Password must contain 12-128 characters.")
        return

    with SessionLocal() as db:
        existing_admin = db.scalar(
            select(User).where(
                User.role == UserRole.ADMIN
            )
        )

        if existing_admin:
            print("An administrator already exists.")
            return

        existing_user = db.scalar(
            select(User).where(User.email == email)
        )

        if existing_user:
            print("This email is already registered.")
            return

        admin = User(
            email=email,
            full_name=full_name,
            password_hash=hash_password(password),
            role=UserRole.ADMIN,
            status=UserStatus.ACTIVE,
            approved_at=datetime.now(timezone.utc),
        )

        try:
            db.add(admin)
            db.flush()

            limits = UserLimit(
                user_id=admin.id,
                daily_request_limit=1000,
                monthly_request_limit=30000,
                daily_token_limit=200000,
                monthly_token_limit=6000000,
                requests_per_minute=10,
                max_concurrent_requests=1,
                max_output_tokens=2048,
                allowed_models=[
                    "qwen3-0.6b-q4_k_m",
                    "qwen3-1.7b-q4_k_m",
                    "qwen2.5-coder-1.5b-q4_k_m",
                    "deepseek-r1-distill-qwen-1.5b-q4_k_m",
                    "qwen3-8b-q4_k_m",
                ],
                allow_external_providers=True,
            )

            db.add(limits)
            db.commit()

            print("\nAdministrator created successfully.")
            print(f"Email: {email}")
            print("Role: admin")
            print("Status: active")

        except IntegrityError:
            db.rollback()
            print("Unable to create administrator.")


if __name__ == "__main__":
    create_admin()
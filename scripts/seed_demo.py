"""Seed repeatable demo users, restaurant, and rider for local/manual testing."""

from datetime import datetime, timezone

from app.core.database import SessionLocal
from app.core.redis import get_redis_client
from app.core.security import hash_password
from app.models.restaurant import Restaurant
from app.models.rider import Rider
from app.models.user import User, UserRole
from app.repositories.restaurant_repository import list_active_restaurants
from app.repositories.rider_repository import get_rider_by_user_id
from app.repositories.user_repository import get_user_by_email
from app.services.location_service import update_rider_location

DEMO_PASSWORD = "DemoPassword123!"


def seed_demo_data() -> None:
    db = SessionLocal()
    try:
        pw_hash = hash_password(DEMO_PASSWORD)
        specs = [
            ("customer@tomato.local", "Demo Customer", UserRole.CUSTOMER),
            ("restaurant@tomato.local", "Demo Kitchen Owner", UserRole.RESTAURANT),
            ("rider@tomato.local", "Demo Rider", UserRole.RIDER),
            ("admin@tomato.local", "Demo Admin", UserRole.ADMIN),
        ]

        users: dict[str, User] = {}
        for email, full_name, role in specs:
            existing = get_user_by_email(db, email)
            if existing is None:
                existing = User(
                    email=email,
                    full_name=full_name,
                    password_hash=pw_hash,
                    role=role,
                )
                db.add(existing)
                db.flush()
            users[role.value] = existing

        rest_owner = users[UserRole.RESTAURANT.value]
        if not any(r.owner_id == rest_owner.id for r in list_active_restaurants(db)):
            db.add(
                Restaurant(
                    owner_id=rest_owner.id,
                    name="Tomato Spice Kitchen",
                    address="Anna Nagar, Chennai",
                    lat=13.0827,
                    lng=80.2707,
                )
            )

        rider_user = users[UserRole.RIDER.value]
        rider = get_rider_by_user_id(db, rider_user.id)
        if rider is None:
            rider = Rider(
                user_id=rider_user.id,
                capacity=2,
                is_online=True,
                last_seen_at=datetime.now(timezone.utc),
            )
            db.add(rider)
            db.flush()

        db.commit()

        try:
            redis_client = get_redis_client()
            update_rider_location(
                redis_client=redis_client,
                rider_id=rider.id,
                lat=13.0830,
                lng=80.2710,
                now_utc=datetime.now(timezone.utc),
            )
        except Exception as exc:
            print(f"Note: skipped Redis GEO seed ({exc})")

        print("Demo accounts ready (password: DemoPassword123!):")
        for email, _name, role in specs:
            print(f"  - {role.value}: {email}")
    finally:
        db.close()


if __name__ == "__main__":
    seed_demo_data()

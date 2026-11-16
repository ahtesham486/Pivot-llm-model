from sqlalchemy import select

from app.core.errors import AppError
from app.models.engine import AdminConfiguration, Entitlement
from app.models.entities import now
from app.services.engine_policy import aware


async def configuration(db, key):
    row = await db.scalar(
        select(AdminConfiguration)
        .where(AdminConfiguration.key == key)
        .order_by(AdminConfiguration.version.desc())
        .limit(1)
    )
    return row


async def require_feature(db, user_id, feature):
    from app.services.foundation_controls import check_flag

    await check_flag(db, feature)
    config = await configuration(db, "access_policy")
    # Existing installations keep creator functionality during migration. Premium
    # commercial features are never enabled by absence of billing configuration.
    creator = {"creator", "planner", "pre_post", "daily3"}
    entitlement = await db.scalar(select(Entitlement).where(Entitlement.user_id == user_id))
    if entitlement and entitlement.expires_at and aware(entitlement.expires_at) <= now():
        raise AppError("ENTITLEMENT_EXPIRED", "Subscription/entitlement has expired", 403)
    features = (
        set(entitlement.data.get("features", []))
        if entitlement
        else set(config.data.get("default_features", list(creator)) if config else creator)
    )
    if feature not in features:
        raise AppError(
            "FEATURE_NOT_INCLUDED",
            "Current entitlement does not include this feature",
            403,
            feature=feature,
        )
    return {
        "feature": feature,
        "plan": entitlement.plan_key if entitlement else "creator_beta",
        "source": "entitlement" if entitlement else "configured_beta_default",
    }

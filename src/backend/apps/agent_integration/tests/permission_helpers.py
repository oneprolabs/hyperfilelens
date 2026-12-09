"""Exercise real account authorization instead of deployment feature switches."""
from unittest import SkipTest
from common.extension_spi import get_authz_provider


def make_reader(user, organization):
    if get_authz_provider() is None:
        raise SkipTest("Read-only roles require the Enterprise authorization provider; Community members have full org authority")
    if get_authz_provider() is not None:
        from apps.membership.models import CustomOrganizationRole, MemberRole

        role, _ = CustomOrganizationRole.objects.get_or_create(
            organization=organization, key="integration-test-reader",
            defaults={"name": "Integration reader", "permissions": ["operations.tasks.view"]},
        )
        MemberRole.objects.filter(user=user, organization=organization).update(role=role.key, resource_scope="own")

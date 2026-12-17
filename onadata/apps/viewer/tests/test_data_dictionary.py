"""Tests for onadata.apps.viewer.models.data_dictionary"""

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import override_settings
from django.utils import timezone

import reversion
from reversion import revisions
from reversion.models import Version

from onadata.apps.logger.models.entity_list import EntityList
from onadata.apps.logger.models.follow_up_form import FollowUpForm
from onadata.apps.logger.models.kms import KMSKey
from onadata.apps.logger.models.registration_form import RegistrationForm
from onadata.apps.logger.models.xform import XForm
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.viewer.models.data_dictionary import DataDictionary
from onadata.libs.kms.tools import encrypt_xform
from onadata.libs.permissions import ROLES
from onadata.libs.utils.user_auth import get_user_default_project


class DataDictionaryTestCase(TestBase):
    """Tests for model DataDictionary"""

    def setUp(self):
        super().setUp()

        self.project = get_user_default_project(self.user)
        self.registration_form = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | geopoint           | location                                   | Tree location            | geometry                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm | circumference_cm                           |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      |                          |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})|                          |                                            |"""
        self.follow_up_form = """
        | survey  |
        |         | type                           | name            | label                            | required |
        |         | select_one_from_file trees.csv | tree            | Select the tree you are visiting | yes      |
        | settings|                                |                 |                                  |          |
        |         | form_title                     | form_id         |  version                         |          |
        |         | Trees follow-up                | trees_follow_up |  2022111801                      |          |
        """

    def _replace_form(self, markdown, data_dict):
        survey, workbook_json = self.md_to_pyxform_survey_and_json(
            markdown, kwargs={"name": "data"}
        )
        data_dict.xml = survey.to_xml()
        data_dict.json = workbook_json
        data_dict.save()

    def test_soft_delete(self):
        """A published form can be soft deleted"""
        data_dict = self._publish_markdown(self.registration_form, self.user)

        data_dict.soft_delete()

        data_dict.refresh_from_db()
        self.assertIsNotNone(data_dict.deleted_at)

    def test_create_registration_form(self):
        """Registration form created successfully"""
        xform = self._publish_markdown(self.registration_form, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "geometry": "location",
                "species": "species",
                "circumference_cm": "circumference",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_within_group(self):
        """A RegistrationForm is created for a form w/ save_to within a group"""
        md = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | begin_group       | tree_details                                | Tree Details             |                                            |
        |          | geopoint           | location                                   | Tree location            | geometry                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm | circumference_cm                           |
        |          | end_group         |                                             |                          |                                            |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      |                          |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})|                          |                                            |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "geometry": "tree_details/location",
                "species": "tree_details/species",
                "circumference_cm": "tree_details/circumference",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_within_repeat(self):
        """A RegistrationForm is created for a form w/ save_to within a repeat"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      |              |              |
        |          | Trees        | trees        |              |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees        | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "year_planted": "tree/year_planted",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_within_group_within_repeat(self):
        """A RegistrationForm is created for a form w/ save_to within group, within repeat"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | begin_group  | tree_details | Tree Details |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_group    |              |              |              |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      |              |              |
        |          | Trees        | trees        |              |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees        | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "year_planted": "tree/tree_details/year_planted",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_within_nested_group_within_repeat(self):
        """A RegistrationForm is created for a form w/ save_to within a nested group, within repeat"""
        md = """
        | survey   |
        |          | type         | name          | label         | save_to      |
        |          | begin_repeat | tree          | Tree          |              |
        |          | begin_group  | tree_details  | Tree Details  |              |
        |          | begin_group  | planting_info | Planting Info |              |
        |          | barcode      | tree_id       | Tree ID       |              |
        |          | text         | year_planted  | Year planted  | year_planted |
        |          | end_group    |               |               |              |
        |          | end_group    |               |               |              |
        |          | end_repeat   |               |               |              |
        | settings |              |               |               |              |
        |          | form_title   | form_id       |               |              |
        |          | Trees        | trees         |               |              |
        | entities |              |               |               |              |
        |          | list_name    | label         |               |              |
        |          | trees        | ${tree_id}    |               |              |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "year_planted": "tree/tree_details/planting_info/year_planted",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_within_nested_repeat(self):
        """A RegistrationForm is created for a form w/ save_to within a nested repeat"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | begin_repeat | inspection   | Inspection   |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      |              |              |
        |          | Trees        | trees        |              |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees        | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="trees").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="trees"
            ).exists()
        )

        reg_form = RegistrationForm.objects.get(xform=xform, entity_list__name="trees")

        self.assertEqual(
            reg_form.get_save_to(),
            {
                "year_planted": "tree/inspection/year_planted",
            },
        )
        self.assertTrue(reg_form.is_active)

    def test_create_reg_form_w_save_to_multi_lists(self):
        """Multiple RegistrationForms are created for a form w/ save_to for different lists"""
        md = """
        | survey   |
        |          | type         | name         | label            | save_to             |
        |          | text         | hhid         | Household ID     | households#id       |
        |          | geopoint     | location     | Location         | households#geometry |
        |          | begin_repeat | member       | Household Member |                     |
        |          | text         | full_name    | Full name        |                     |
        |          | text         | phone_number | Phone number     | members#phone       |
        |          | end_repeat   |              |                  |                     |
        | settings |              |              |                  |                     |
        |          | form_title   | form_id      |                  |                     |
        |          | Households   | households   |                  |                     |
        | entities |              |              |                  |                     |
        |          | list_name    | label        |                  |                     |
        |          | households   | ${hhid}      |                  |                     |
        |          | members      | ${full_name} |                  |                     |
        """
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(EntityList.objects.filter(name="households").exists())
        self.assertTrue(EntityList.objects.filter(name="members").exists())
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="households"
            ).exists()
        )
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=xform, entity_list__name="members"
            ).exists()
        )

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="households"
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="members"
        )

        self.assertEqual(
            households_reg_form.get_save_to(),
            {
                "id": "hhid",
                "geometry": "location",
            },
        )
        self.assertEqual(
            members_reg_form.get_save_to(),
            {
                "phone": "member/phone_number",
            },
        )
        self.assertTrue(households_reg_form.is_active)
        self.assertTrue(members_reg_form.is_active)

    def test_create_reg_form_w_duplicate_field_in_group(self):
        """save_to maps to the correct field when a field name recurs in a group"""
        md = """
        | survey   |
        |          | type        | name            | label           | save_to         |
        |          | text        | code            | Household code  | households#code |
        |          | begin_group | primary_contact | Primary Contact |                 |
        |          | text        | code            | Contact code    | members#code    |
        |          | end_group   |                 |                 |                 |
        | settings |             |                 |                 |                 |
        |          | form_title  | form_id         |                 |                 |
        |          | Households  | households      |                 |                 |
        | entities |             |                 |                 |                 |
        |          | list_name   | label           |                 |                 |
        |          | households  | Household       |                 |                 |
        |          | members     | Member          |                 |                 |
        """
        xform = self._publish_markdown(md, self.user)

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="households"
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="members"
        )

        self.assertEqual(households_reg_form.get_save_to(), {"code": "code"})
        self.assertEqual(
            members_reg_form.get_save_to(), {"code": "primary_contact/code"}
        )

    def test_create_reg_form_w_duplicate_field_in_repeat(self):
        """save_to maps to the correct field when a field name recurs in a repeat"""
        md = """
        | survey   |
        |          | type         | name       | label          | save_to         |
        |          | text         | code       | Household code | households#code |
        |          | begin_repeat | member     | Member         |                 |
        |          | text         | code       | Member code    | members#code    |
        |          | end_repeat   |            |                |                 |
        | settings |              |            |                |                 |
        |          | form_title   | form_id    |                |                 |
        |          | Households   | households |                |                 |
        | entities |              |            |                |                 |
        |          | list_name    | label      |                |                 |
        |          | households   | Household  |                |                 |
        |          | members      | Member     |                |                 |
        """
        xform = self._publish_markdown(md, self.user)

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="households"
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list__name="members"
        )

        self.assertEqual(households_reg_form.get_save_to(), {"code": "code"})
        self.assertEqual(members_reg_form.get_save_to(), {"code": "member/code"})

    def test_replace_list_form_w_mult_list(self):
        """Replacing a entities list for a form w/ multiple lists works"""
        md = """
        | survey   |
        |          | type         | name         | label            | save_to             |
        |          | text         | hhid         | Household ID     | households#id       |
        |          | geopoint     | location     | Location         | households#geometry |
        |          | begin_repeat | member       | Household Member |                     |
        |          | text         | full_name    | Full name        |                     |
        |          | text         | phone_number | Phone number     | members#phone       |
        |          | end_repeat   |              |                  |                     |
        | settings |              |              |                  |                     |
        |          | form_title   | form_id      |                  |                     |
        |          | Households   | households   |                  |                     |
        | entities |              |              |                  |                     |
        |          | list_name    | label        |                  |                     |
        |          | households   | ${hhid}      |                  |                     |
        |          | members      | ${full_name} |                  |                     |
        """
        data_dict = self._publish_markdown(md, self.user)
        # `members` list replaced by `contacts`
        md = """
        | survey   |
        |          | type         | name         | label            | save_to             |
        |          | text         | hhid         | Household ID     | households#id       |
        |          | geopoint     | location     | Location         | households#geometry |
        |          | begin_repeat | member       | Household Member |                     |
        |          | text         | full_name    | Full name        |                     |
        |          | text         | phone_number | Phone number     | contacts#phone      |
        |          | end_repeat   |              |                  |                     |
        | settings |              |              |                  |                     |
        |          | form_title   | form_id      |                  |                     |
        |          | Households   | households   |                  |                     |
        | entities |              |              |                  |                     |
        |          | list_name    | label        |                  |                     |
        |          | households   | ${hhid}      |                  |                     |
        |          | contacts     | ${full_name} |                  |                     |
        """
        self._replace_form(md, data_dict)

        # A new EntityList is created
        self.assertTrue(EntityList.objects.filter(name="contacts").exists())
        # A new RegistrationForm referencing the new entity list is
        # created for the XForm
        self.assertTrue(
            RegistrationForm.objects.filter(
                xform=data_dict, entity_list__name="contacts"
            ).exists()
        )

        contacts_reg_form = RegistrationForm.objects.get(
            xform=data_dict, entity_list__name="contacts"
        )

        self.assertEqual(
            contacts_reg_form.get_save_to(),
            {
                "phone": "member/phone_number",
            },
        )
        self.assertTrue(contacts_reg_form.is_active)

        # RegistrationForm contributing to the replaced EntityList
        # should be disabled
        members_reg_form = RegistrationForm.objects.get(
            xform=data_dict, entity_list__name="members"
        )

        self.assertFalse(members_reg_form.is_active)

        # RegistrationForm contributing to the unchanged EntityList
        # should remain active
        households_reg_form = RegistrationForm.objects.get(
            xform=data_dict, entity_list__name="households"
        )

        self.assertTrue(households_reg_form.is_active)

    def test_create_follow_up_form(self):
        """Follow up form created successfully"""
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        xform = self._publish_markdown(self.follow_up_form, self.user)

        self.assertTrue(
            FollowUpForm.objects.filter(entity_list__name="trees", xform=xform).exists()
        )
        self.assertTrue(
            MetaData.objects.filter(
                object_id=xform.pk,
                data_type="media",
                data_value=f"entity_list {entity_list.pk} trees",
            ).exists()
        )

        follow_up_form = FollowUpForm.objects.get(
            entity_list__name="trees", xform=xform
        )

        self.assertTrue(follow_up_form.is_active)

    def test_create_follow_up_w_props_within_group(self):
        """Follow up form with dataset within group works"""
        md = """
        | survey  |
        |         | type                           | name            | label                            | required |
        |         | begin_group                    | tree_details    | Tree Details                    |          |
        |         | select_one_from_file trees.csv | tree            | Select the tree you are visiting | yes      |
        |         | end_group                      |                 |                                  |          |
        | settings|                                |                 |                                  |          |
        |         | form_title                     | form_id         |  version                         |          |
        |         | Trees follow-up                | trees_follow_up |  2022111801                      |          |
        """
        # Simulate existing trees dataset
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(
            FollowUpForm.objects.filter(entity_list__name="trees", xform=xform).exists()
        )
        self.assertTrue(
            MetaData.objects.filter(
                object_id=xform.pk,
                data_type="media",
                data_value=f"entity_list {entity_list.pk} trees",
            ).exists()
        )

        follow_up_form = FollowUpForm.objects.get(
            entity_list__name="trees", xform=xform
        )

        self.assertTrue(follow_up_form.is_active)

    def test_create_follow_w_select_multiple(self):
        """A form with select multiple form EntityList works"""
        md = """
        | survey  |
        |         | type                           | name            | label                            | required |
        |         | select_multiple trees.csv      | trees           | Select the trees you are visiting | yes      |
        | settings|                                |                 |                                  |          |
        |         | form_title                     | form_id         |  version                         |          |
        |         | Trees follow-up                | trees_follow_up |  2022111801                      |          |
        """
        # Simulate existing trees dataset
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        xform = self._publish_markdown(md, self.user)

        self.assertTrue(
            FollowUpForm.objects.filter(entity_list__name="trees", xform=xform).exists()
        )
        self.assertTrue(
            MetaData.objects.filter(
                object_id=xform.pk,
                data_type="media",
                data_value=f"entity_list {entity_list.pk} trees",
            ).exists()
        )

    def test_follow_up_form_list_not_found(self):
        """Entity list not found when publishing followup form"""
        self._publish_markdown(self.follow_up_form, self.user)
        self.assertEqual(XForm.objects.count(), 1)
        self.assertEqual(FollowUpForm.objects.count(), 0)

    def test_replace_form_entities_save_to(self):
        """Replacing entity properties works"""
        data_dict = self._publish_markdown(self.registration_form, self.user)
        registration_form = RegistrationForm.objects.first()
        self.assertEqual(
            registration_form.get_save_to(),
            {
                "geometry": "location",
                "species": "species",
                "circumference_cm": "circumference",
            },
        )
        md = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | geopoint           | location                                   | Tree location            | location                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm |                                            |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      |                          |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})|                          |                                            |"""
        self._replace_form(md, data_dict)
        registration_form.refresh_from_db()
        self.assertEqual(
            registration_form.get_save_to(),
            {
                "location": "location",
                "species": "species",
            },
        )

    def test_replace_list(self):
        """Replacing a entities list works"""
        data_dict = self._publish_markdown(self.registration_form, self.user)
        # name changed entities list_name to `trees_registration`
        md = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | geopoint           | location                                   | Tree location            | geometry                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm | circumference_cm                           |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      |                          |                                            |
        |          | trees_registration | concat(${circumference}, "cm ", ${species})|                          |                                            |"""
        self._replace_form(md, data_dict)
        # A new EntityList is created
        self.assertTrue(EntityList.objects.filter(name="trees_registration").exists())
        # A new RegistrationForm referencing the new entity list is
        # created for the XForm
        latest_form = XForm.objects.all().order_by("-pk").first()
        self.assertTrue(
            RegistrationForm.objects.filter(
                entity_list__name="trees_registration", xform=latest_form
            ).exists()
        )
        # RegistrationForm contributing to the previous EntityList
        # should be disabled
        registration_forms = RegistrationForm.objects.all().order_by("pk")
        prev_registration_form = registration_forms[0]
        new_registration_form = registration_forms[1]
        self.assertFalse(prev_registration_form.is_active)
        self.assertTrue(new_registration_form.is_active)

    def test_replace_form_remove_entities(self):
        """Removing entities definition disables registration form"""
        data_dict = self._publish_markdown(self.registration_form, self.user)
        md = """
        | survey   |
        |          | type               | name               | label                    |                                            |
        |          | geopoint           | location           | Tree location            |                                            |
        |          | select_one species | species            | Tree species             |                                            |
        |          | integer            | circumference      | Tree circumference in cm |                                            |
        |          | text               | intake_notes       | Intake notes             |                                            |
        | choices  |                    |                    |                          |                                            |
        |          | list_name          | name               | label                    |                                            |
        |          | species            | wallaba            | Wallaba                  |                                            |
        |          | species            | mora               | Mora                     |                                            |
        |          | species            | purpleheart        | Purpleheart              |                                            |
        |          | species            | greenheart         | Greenheart               |                                            |
        | settings |                    |                    |                          |                                            |
        |          | form_title         | form_id            | version                  | instance_name                              |
        |          | Trees registration | trees_registration | 2022110901               | concat(${circumference}, "cm ", ${species})|"""
        self._replace_form(md, data_dict)
        registration_form = RegistrationForm.objects.first()
        self.assertFalse(registration_form.is_active)

    def test_registration_form_reactivated(self):
        """Existing RegistrationForm if disabled is activated"""
        data_dict = self._publish_markdown(self.registration_form, self.user)
        registration_form = RegistrationForm.objects.first()
        # Disable registration form
        registration_form.is_active = False
        registration_form.save()
        registration_form.refresh_from_db()
        self.assertFalse(registration_form.is_active)
        # Replace
        self._replace_form(self.registration_form, data_dict)
        registration_form.refresh_from_db()
        self.assertTrue(registration_form.is_active)

    def test_followup_form_remove_dataset(self):
        """FollowUpForm is deactivated if entity dataset reference removed"""
        # Simulate existing trees dataset
        EntityList.objects.create(name="trees", project=self.project)
        data_dict = self._publish_markdown(self.follow_up_form, self.user)
        follow_up_form = FollowUpForm.objects.filter(entity_list__name="trees").first()
        self.assertTrue(follow_up_form.is_active)
        # Replace
        md = """
        | survey  |
        |         | type            | name             | label                         |
        |         | text            | tree             | What is the name of the tree? |
        |         | integer         | circumference    | Tree circumeference in cm     |
        | settings|                 |                  |                               |
        |         | form_title      | form_id          |  version                      |
        |         | Trees follow-up | trees_follow_up  |  2022111801                   |
        """
        self._replace_form(md, data_dict)
        follow_up_form.refresh_from_db()
        self.assertFalse(follow_up_form.is_active)

    def test_reactivate_followup_form(self):
        """FollowUpForm is re-activated if previously activated

        If entity dataset is referenced again, deactivate FollowUpForm
        is re-activated
        """
        # Simulate existing deactivate FollowUpForm
        md = """
        | survey  |
        |         | type            | name           | label                         |
        |         | text            | tree           | What is the name of the tree? |
        |         | integer         | circumference  | Tree circumeference in cm     |
        | settings|                 |                |                               |
        |         | form_title      | form_id        |  version                      |
        |         | Trees follow-up | trees_follow_up|  2022111801                   |
        """
        data_dict = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        xform = XForm.objects.first()
        form = FollowUpForm.objects.create(
            entity_list=entity_list, xform=xform, is_active=False
        )
        self.assertFalse(form.is_active)
        # Replace
        self._replace_form(self.follow_up_form, data_dict)
        form.refresh_from_db()
        self.assertTrue(form.is_active)

    def test_cache_invalidated(self):
        """Various caches are invalidated when form is created/replaced"""
        cache_keys = [
            f"ps-project_forms-{self.project.pk}",
            f"ps-project_base_forms-{self.project.pk}",
            f"xfm-host-list-{self.project.pk}-Project-anon",
        ]

        for role in ROLES:
            cache_keys.append(f"xfm-host-list-{self.project.pk}-Project-{role}")

        for key in cache_keys:
            cache.set(key, "data")

        data_dict = self._publish_markdown(self.registration_form, self.user)

        for key in cache_keys:
            self.assertIsNone(cache.get(key))

        # Reset caches
        xform = XForm.objects.get(pk=data_dict.pk)
        cache_keys.append(f"xfm-host-list-{xform.pk}-XForm-anon")

        for role in ROLES:
            cache_keys.append(f"xfm-host-list-{xform.pk}-XForm-{role}")

        for key in cache_keys:
            cache.set(key, "data")

        # Replace form
        self._replace_form(self.follow_up_form, data_dict)

        for key in cache_keys:
            self.assertIsNone(cache.get(key))

    def test_kms_encryption(self):
        """XForm is auto-encrypted using managed key."""
        org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        content_type = ContentType.objects.get_for_model(org)
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=content_type,
            object_id=org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        md = """
        | survey  |
        |         | type        | name           | label      |
        |         | text        | name           | First Name |
        |         | text        | age            | Age        |
        | settings|             |                |            |
        |         | form_title  | form_id        |            |
        |         | Students    | students       |            |
        """
        # XForm is encrypted if config is enabled
        with override_settings(KMS_AUTO_ENCRYPT_XFORM=True):
            xform = self._publish_markdown(md, org.user, id_string="a")
            xform.refresh_from_db()

            self.assertTrue(xform.encrypted)
            self.assertTrue(xform.is_managed)

        # XForm is not encrypted if config disabled
        with override_settings(KMS_AUTO_ENCRYPT_XFORM=False):
            xform = self._publish_markdown(md, org.user, id_string="b")
            xform.refresh_from_db()

            self.assertFalse(xform.encrypted)

        # XForm is not encrypted if config missing
        xform = self._publish_markdown(md, org.user, id_string="c")
        xform.refresh_from_db()

        self.assertFalse(xform.encrypted)

        # XForm is not encrypted if owner is not organization
        with override_settings(KMS_AUTO_ENCRYPT_XFORM=True):
            xform = self._publish_markdown(md, self.user, id_string="d")
            xform.refresh_from_db()

            self.assertFalse(xform.encrypted)

        # XForm is not encrypted if already encrypted and
        # KMS_OVERRIDE_CUSTOM_ENCRYPTION is False
        with override_settings(
            KMS_AUTO_ENCRYPT_XFORM=True, KMS_OVERRIDE_CUSTOM_ENCRYPTION=False
        ):
            custom_md = """
            | survey  |
            |         | type        | name           | label      |
            |         | text        | name           | First Name |
            |         | text        | age            | Age        |
            | settings|             |                |            |
            |         | form_title  | form_id        | public_key |
            |         | Students    | students       | fake-pub   |
            """
            xform = self._publish_markdown(custom_md, org.user, id_string="e")
            xform.refresh_from_db()

            self.assertTrue(xform.encrypted)
            self.assertFalse(xform.is_managed)

        # XForm is encrypted if already encrypted and
        # KMS_OVERRIDE_CUSTOM_ENCRYPTION is True
        with override_settings(
            KMS_AUTO_ENCRYPT_XFORM=True, KMS_OVERRIDE_CUSTOM_ENCRYPTION=True
        ):
            xform = self._publish_markdown(custom_md, org.user, id_string="f")
            xform.refresh_from_db()

            self.assertTrue(xform.encrypted)
            self.assertTrue(xform.is_managed)

        # Initial XForm version is updated when XForm is encrypted
        md = """
        | survey  |
        |         | type        | name           | label      |
        |         | text        | name           | First Name |
        |         | text        | age            | Age        |
        | settings|             |                |            |
        |         | form_title  | form_id        | version    |
        |         | Students    | students       | 202504221539|
        """
        with override_settings(KMS_AUTO_ENCRYPT_XFORM=True):
            xform = self._publish_markdown(md, org.user, id_string="g")
            xform.refresh_from_db()

            self.assertTrue(xform.encrypted)
            self.assertTrue(xform.is_managed)
            self.assertNotEqual(xform.version, "202504221539")

        # XForm is not encrypted if KMSKey missing
        kms_key.delete()

        with override_settings(KMS_AUTO_ENCRYPT_XFORM=True):
            xform = self._publish_markdown(md, org.user, id_string="h")
            xform.refresh_from_db()

            self.assertFalse(xform.encrypted)

    def test_replace_managed_form_keeps_managed_key(self):
        """Re-reading the XLSForm of a managed form keeps the managed public key."""
        org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=ContentType.objects.get_for_model(org),
            object_id=org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        text_xls_form = (
            "survey\r\n"
            ",type,name,label\r\n"
            ",text,fruit,Fruit\r\n"
            "settings\r\n"
            ",form_title,id_string\r\n"
            ",Fruits,fruits\r\n"
        )
        data_dict = DataDictionary.objects.create(
            created_by=self.user,
            user=org.user,
            xls=ContentFile(text_xls_form.encode(), name="fruits.csv"),
            project=get_user_default_project(org.user),
        )
        encrypt_xform(XForm.objects.get(pk=data_dict.pk), encrypted_by=self.user)
        XForm.objects.filter(pk=data_dict.pk).update(num_of_submissions=1)
        data_dict = DataDictionary.objects.get(pk=data_dict.pk)
        updated_text_xls_form = text_xls_form.replace(",Fruits,", ",Fruits updated,")
        data_dict.xls = ContentFile(updated_text_xls_form.encode(), name="fruits.csv")

        data_dict.save()

        xform = XForm.objects.get(pk=data_dict.pk)
        self.assertEqual(xform.title, "Fruits updated")
        self.assertTrue(xform.encrypted)
        self.assertEqual(xform.json["public_key"], kms_key.public_key)
        self.assertIn(f'base64RsaPublicKey="{kms_key.public_key}"', xform.xml)
        self.assertEqual(xform.hash, xform.get_hash())

    def test_str_includes_deletion_suffix(self):
        """String representation includes the deletion suffix if missing"""
        deleted_at = timezone.now()
        suffix = deleted_at.strftime("-deleted-at-%s")
        long_id_string = "x" * 95
        # Suffix missing from stored id_string is included
        data_dictionary = DataDictionary(
            id_string=long_id_string, deleted_at=deleted_at
        )
        self.assertEqual(str(data_dictionary), f"{long_id_string}{suffix}")
        # Suffix present in stored id_string is not duplicated
        data_dictionary = DataDictionary(
            id_string=f"trees{suffix}", deleted_at=deleted_at
        )
        self.assertEqual(str(data_dictionary), f"trees{suffix}")


class DataDictionaryReversionRegistrationTestCase(TestBase):
    """Test DataDictionary is registered with django-reversion."""

    def test_data_dictionary_is_registered(self):
        """DataDictionary is registered with django-reversion."""
        self.assertTrue(reversion.is_registered(DataDictionary))

    def test_revision_recorded_and_read(self):
        """A DataDictionary saved in a revision is recorded and readable."""
        self._publish_transportation_form()
        data_dictionary = DataDictionary.objects.get(pk=self.xform.pk)

        with revisions.create_revision():
            revisions.add_to_revision(data_dictionary)

        version = Version.objects.get_for_object(data_dictionary).first()
        self.assertIsNotNone(version)
        self.assertEqual(version.field_dict["id_string"], self.xform.id_string)

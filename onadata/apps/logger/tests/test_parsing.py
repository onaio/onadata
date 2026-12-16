# vim: ai ts=4 sts=4 et sw=4 fileencoding=utf-8
import json
import os
import re

from django.test import SimpleTestCase

from defusedxml import minidom

from onadata.apps.logger.models.xform import XForm
from onadata.apps.logger.xform_instance_parser import (
    XFormInstanceParser,
    _xml_node_to_dict,
    clean_and_parse_xml,
    get_deprecated_uuid_from_xml,
    get_entity_group_data,
    get_entity_label_from_node,
    get_entity_nodes_from_xml,
    get_meta_from_xml,
    get_uuid_from_xml,
    is_encrypted_submission,
    xpath_from_xml_node,
)
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.utils.common_tags import XFORM_ID_STRING

XML = "xml"
DICT = "dict"
FLAT_DICT = "flat_dict"
ID = XFORM_ID_STRING


class TestXFormInstanceParser(TestBase):
    def _publish_and_submit_new_repeats(self):
        self._create_user_and_login()
        # publish our form which contains some some repeats
        xls_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/new_repeats/new_repeats.xlsx",
        )
        count = XForm.objects.count()
        self._publish_xls_file_and_set_xform(xls_file_path)
        self.assertEqual(count + 1, XForm.objects.count())

        # submit an instance
        xml_submission_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/new_repeats/instances/" "new_repeats_2012-07-05-14-33-53.xml",
        )
        self._make_submission(xml_submission_file_path)
        self.assertEqual(self.response.status_code, 201)

        # load xml file to parse and compare
        xml_file = open(xml_submission_file_path)
        self.xml = xml_file.read()
        xml_file.close()

    def test_parse_xform_nested_repeats(self):
        self._publish_and_submit_new_repeats()
        parser = XFormInstanceParser(self.xml, self.xform)
        dict = parser.to_dict()
        expected_dict = {
            "new_repeats": {
                "info": {"age": "80", "name": "Adam"},
                "kids": {
                    "kids_details": [
                        {"kids_age": "50", "kids_name": "Abel"},
                    ],
                    "has_kids": "1",
                },
                "web_browsers": "chrome ie",
                "gps": "-1.2627557 36.7926442 0.0 30.0",
            }
        }
        self.assertEqual(dict, expected_dict)

        flat_dict = parser.to_flat_dict()
        expected_flat_dict = {
            "gps": "-1.2627557 36.7926442 0.0 30.0",
            "kids/kids_details": [
                {
                    "kids/kids_details/kids_name": "Abel",
                    "kids/kids_details/kids_age": "50",
                }
            ],
            "kids/has_kids": "1",
            "info/age": "80",
            "web_browsers": "chrome ie",
            "info/name": "Adam",
        }
        self.assertEqual(flat_dict, expected_flat_dict)

    def test_xpath_from_xml_node(self):
        xml_str = (
            "<?xml version='1.0' ?><test_item_name_matches_repeat "
            'id="repeat_child_name_matches_repeat">'
            "<formhub><uuid>c911d71ce1ac48478e5f8bac99addc4e</uuid>"
            "</formhub><gps><gps>-1.2625149 36.7924478 0.0 30.0</gps>"
            "<info>Yo</info></gps><gps>"
            "<gps>-1.2625072 36.7924328 0.0 30.0</gps>"
            "<info>What</info></gps></test_item_name_matches_repeat>"
        )
        clean_xml_str = xml_str.strip()
        clean_xml_str = re.sub(r">\s+<", "><", clean_xml_str)
        root_node = minidom.parseString(clean_xml_str).documentElement
        # get the first top-level gps element
        gps_node = root_node.firstChild.nextSibling
        self.assertEqual(gps_node.nodeName, "gps")
        # get the info element within the gps element
        info_node = gps_node.getElementsByTagName("info")[0]
        # create an xpath that should look like gps/info
        xpath = xpath_from_xml_node(info_node)
        self.assertEqual(xpath, "gps/info")

    def test_get_meta_from_xml(self):
        with open(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "fixtures",
                "tutorial",
                "instances",
                "tutorial_2012-06-27_11-27-53_w_uuid_edited.xml",
            ),
            "r",
        ) as xml_file:
            xml_str = xml_file.read()
        instanceID = get_meta_from_xml(xml_str, "instanceID")
        self.assertEqual(instanceID, "uuid:2d8c59eb-94e9-485d-a679-b28ffe2e9b98")
        deprecatedID = get_meta_from_xml(xml_str, "deprecatedID")
        self.assertEqual(deprecatedID, "uuid:729f173c688e482486a48661700455ff")

    def test_get_meta_from_xml_without_uuid_returns_none(self):
        with open(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "fixtures",
                "tutorial",
                "instances",
                "tutorial_2012-06-27_11-27-53.xml",
            ),
            "r",
        ) as xml_file:
            xml_str = xml_file.read()
        instanceID = get_meta_from_xml(xml_str, "instanceID")
        self.assertIsNone(instanceID)

    def test_get_uuid_from_xml(self):
        with open(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "fixtures",
                "tutorial",
                "instances",
                "tutorial_2012-06-27_11-27-53_w_uuid.xml",
            ),
            "r",
        ) as xml_file:
            xml_str = xml_file.read()
        instanceID = get_uuid_from_xml(xml_str)
        self.assertEqual(instanceID, "729f173c688e482486a48661700455ff")

    def test_get_deprecated_uuid_from_xml(self):
        with open(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "fixtures",
                "tutorial",
                "instances",
                "tutorial_2012-06-27_11-27-53_w_uuid_edited.xml",
            ),
            "r",
        ) as xml_file:
            xml_str = xml_file.read()
        deprecatedID = get_deprecated_uuid_from_xml(xml_str)
        self.assertEqual(deprecatedID, "729f173c688e482486a48661700455ff")

    def test_parse_xform_nested_repeats_multiple_nodes(self):
        self._create_user_and_login()
        # publish our form which contains some some repeats
        xls_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/new_repeats/new_repeats.xlsx",
        )
        count = XForm.objects.count()
        self._publish_xls_file_and_set_xform(xls_file_path)
        self.assertEqual(count + 1, XForm.objects.count())

        # submit an instance
        xml_submission_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/new_repeats/instances/" "multiple_nodes_error.xml",
        )
        self._make_submission(xml_submission_file_path)
        self.assertEqual(201, self.response.status_code)

    def test_multiple_media_files_on_encrypted_form(self):
        self._create_user_and_login()
        # publish our form which contains some some repeats
        xls_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/tutorial_encrypted/tutorial_encrypted.xlsx",
        )
        count = XForm.objects.count()
        self._publish_xls_file_and_set_xform(xls_file_path)
        self.assertEqual(count + 1, XForm.objects.count())

        # submit an instance
        xml_submission_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/tutorial_encrypted/instances/tutorial_encrypted.xml",
        )
        self._make_submission(xml_submission_file_path)
        self.assertNotContains(
            self.response, "Multiple nodes with the same name", status_code=201
        )

        # load xml file to parse and compare
        xml_file = open(xml_submission_file_path)
        self.xml = xml_file.read()
        xml_file.close()

        parser = XFormInstanceParser(self.xml, self.xform)
        dict = parser.to_dict()

        expected_list = [
            {"file": "1483528430996.jpg.enc"},
            {"file": "1483528445767.jpg.enc"},
        ]
        self.assertEqual(dict.get("data").get("media"), expected_list)

        flat_dict = parser.to_flat_dict()
        expected_flat_list = [
            {"media/file": "1483528430996.jpg.enc"},
            {"media/file": "1483528445767.jpg.enc"},
        ]
        self.assertEqual(flat_dict.get("media"), expected_flat_list)

    def _encrypted_envelope_single_media(self):
        return f"""
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="{self.xform.id_string}" version="{self.xform.version}">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:8780874c-fe70-4060-ab6e-c8e5228ed85f</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()

    def test_media_list_on_managed_form_encrypted_flag_off(self):
        """A single media file parses as a list when a managed form's
        encrypted flag is off."""
        self._publish_managed_form()
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False)
        self.xform.refresh_from_db()

        parser = XFormInstanceParser(
            self._encrypted_envelope_single_media(), self.xform
        )

        self.assertEqual(
            parser.to_dict().get("data").get("media"), [{"file": "sunset.png.enc"}]
        )
        self.assertEqual(
            parser.to_flat_dict().get("media"), [{"media/file": "sunset.png.enc"}]
        )

    def test_media_list_after_encryption_disabled(self):
        """A single media file parses as a list after managed encryption
        is disabled."""
        self._publish_managed_form()
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False, is_managed=False)
        self.xform.refresh_from_db()

        parser = XFormInstanceParser(
            self._encrypted_envelope_single_media(), self.xform
        )

        self.assertEqual(
            parser.to_dict().get("data").get("media"), [{"file": "sunset.png.enc"}]
        )
        self.assertEqual(
            parser.to_flat_dict().get("media"), [{"media/file": "sunset.png.enc"}]
        )

    def test_xml_repeated_nodes_to_dict(self):
        xml_file = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "../fixtures/repeated_nodes.xml"
        )
        json_file = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../fixtures/repeated_nodes_expected_results.json",
        )
        with open(xml_file) as file:
            xml_dict = _xml_node_to_dict(clean_and_parse_xml(file.read()))
            self.assertTrue(xml_dict["#document"]["RW_OUNIS_2016"]["S2A"])
            self.assertEqual(3, len(xml_dict["#document"]["RW_OUNIS_2016"]["S2A"]))
            with open(json_file) as file:
                self.assertEqual(json.loads(file.read()), xml_dict)


class IsEncryptedSubmissionTestCase(SimpleTestCase):
    """Tests for is_encrypted_submission"""

    def test_encrypted_submission(self):
        """An encrypted envelope is encrypted"""
        xml = (
            '<data xmlns="http://opendatakit.org/submissions" encrypted="yes" '
            'id="nature"><base64EncryptedKey>key</base64EncryptedKey>'
            "<encryptedXmlFile>submission.xml.enc</encryptedXmlFile></data>"
        )

        self.assertTrue(is_encrypted_submission(xml))

    def test_unencrypted_submission(self):
        """A plain submission is not encrypted"""
        xml = '<data id="nature"><name>Sunset</name></data>'

        self.assertFalse(is_encrypted_submission(xml))

    def test_invalid_xml(self):
        """XML that cannot be parsed is not encrypted"""
        self.assertFalse(is_encrypted_submission("<data encrypted="))


class GetEntityNodesFromXmlTestCase(SimpleTestCase):
    """Tests for get_entity_nodes_from_xml"""

    def test_top_level_entity(self):
        """A top-level entity node is returned"""
        xml = (
            "<data>"
            "<species>purpleheart</species>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            '<entity dataset="trees" create="1" id="dbee4c32">'
            "<label>Purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        entity_nodes = get_entity_nodes_from_xml(xml)

        self.assertEqual(len(entity_nodes), 1)
        self.assertEqual(entity_nodes[0].getAttribute("id"), "dbee4c32")

    def test_entities_within_repeat(self):
        """An entity node is returned for each repeat instance in order"""
        xml = (
            "<data>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="b"><label>2</label></entity>'
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        entity_nodes = get_entity_nodes_from_xml(xml)

        self.assertEqual([node.getAttribute("id") for node in entity_nodes], ["a", "b"])


class GetEntityLabelFromNodeTestCase(SimpleTestCase):
    """Tests for get_entity_label_from_node"""

    def test_returns_label(self):
        """The label defined within an entity node is returned"""
        xml = (
            "<data>"
            "<meta>"
            '<entity dataset="trees" create="1" id="dbee4c32">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        entity_node = get_meta_from_xml(xml, "entity")

        self.assertEqual(get_entity_label_from_node(entity_node), "300cm purpleheart")

    def test_label_with_only_comment_or_processing_instruction_blank(self):
        """A label holding only a comment or processing instruction is blank"""
        for label_xml in ("<label><!-- none --></label>", "<label><?pi none?></label>"):
            with self.subTest(label_xml=label_xml):
                xml = (
                    "<data>"
                    "<meta>"
                    f'<entity dataset="trees" update="1" id="dbee4c32">{label_xml}</entity>'
                    "</meta>"
                    "</data>"
                )
                entity_node = get_meta_from_xml(xml, "entity")

                self.assertEqual(get_entity_label_from_node(entity_node), "")


class GetEntityGroupDataTestCase(SimpleTestCase):
    """Tests for get_entity_group_data"""

    def test_top_level_entity(self):
        """All submission fields are returned for a top-level entity"""
        xml = (
            "<data>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<meta>"
            '<entity dataset="trees" create="1" id="dbee4c32">'
            "<label>Purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        entity_node = get_meta_from_xml(xml, "entity")

        self.assertEqual(
            get_entity_group_data(entity_node),
            {"species": "purpleheart", "circumference": "300"},
        )

    def test_entity_within_repeat(self):
        """Only the entity's repeat instance fields are returned"""
        xml = (
            "<data>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="b"><label>2</label></entity>'
            "</meta>"
            "</tree>"
            "</data>"
        )
        entity_nodes = get_entity_nodes_from_xml(xml)

        self.assertEqual(
            get_entity_group_data(entity_nodes[0]),
            {"tree/tree_id": "1"},
        )
        self.assertEqual(
            get_entity_group_data(entity_nodes[1]),
            {"tree/tree_id": "2"},
        )

    def test_empty_fields_blank(self):
        """A repeat instance's empty fields are returned blank"""
        xml = (
            "<data>"
            "<tree>"
            "<tree_id/>"
            "<year_planted/>"
            "<meta>"
            '<entity dataset="trees" update="1" id="a" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<year_planted>2016</year_planted>"
            "<meta>"
            '<entity dataset="trees" update="1" id="b" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "</data>"
        )
        entity_nodes = get_entity_nodes_from_xml(xml)

        # The first repeat instance is entirely empty
        self.assertEqual(
            get_entity_group_data(entity_nodes[0]),
            {"tree/tree_id": "", "tree/year_planted": ""},
        )
        self.assertEqual(
            get_entity_group_data(entity_nodes[1]),
            {"tree/tree_id": "2", "tree/year_planted": "2016"},
        )

    def test_entity_within_nested_repeat(self):
        """Only the entity's nested repeat instance fields are returned"""
        xml = (
            "<data>"
            "<tree>"
            "<inspection>"
            "<tree_id>1</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</inspection>"
            "<inspection>"
            "<tree_id>2</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="b"><label>2</label></entity>'
            "</meta>"
            "</inspection>"
            "</tree>"
            "<tree>"
            "<inspection>"
            "<tree_id>3</tree_id>"
            "<meta>"
            '<entity dataset="trees" create="1" id="c"><label>3</label></entity>'
            "</meta>"
            "</inspection>"
            "</tree>"
            "</data>"
        )
        entity_nodes = get_entity_nodes_from_xml(xml)

        self.assertEqual(
            get_entity_group_data(entity_nodes[0]),
            {"tree/inspection/tree_id": "1"},
        )
        self.assertEqual(
            get_entity_group_data(entity_nodes[1]),
            {"tree/inspection/tree_id": "2"},
        )
        self.assertEqual(
            get_entity_group_data(entity_nodes[2]),
            {"tree/inspection/tree_id": "3"},
        )

    def test_field_with_only_comment_or_processing_instruction_blank(self):
        """A field holding only a comment or processing instruction is blank"""
        xml = (
            "<data>"
            "<species><!-- no value --></species>"
            "<circumference><?pi no value?></circumference>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</data>"
        )
        entity_node = get_meta_from_xml(xml, "entity")

        self.assertEqual(
            get_entity_group_data(entity_node),
            {"species": "", "circumference": ""},
        )

    def test_value_split_across_nodes(self):
        """A field value split by a comment or CDATA section is returned whole"""
        xml = (
            "<data>"
            "<species>purple<![CDATA[heart]]></species>"
            "<circumference>4<!-- note -->2</circumference>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</data>"
        )
        entity_node = get_meta_from_xml(xml, "entity")

        self.assertEqual(
            get_entity_group_data(entity_node),
            {"species": "purpleheart", "circumference": "42"},
        )

    def test_space_between_cdata_sections_kept(self):
        """A space separating CDATA sections is part of the value"""
        value = "<![CDATA[red]]> <![CDATA[oak]]>"
        xml = (
            "<data>"
            f"<species>{value}</species>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a">'
            f"<label>{value}</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        entity_node = get_entity_nodes_from_xml(xml)[0]

        self.assertEqual(get_entity_group_data(entity_node), {"species": "red oak"})
        self.assertEqual(get_entity_label_from_node(entity_node), "red oak")

    def test_whitespace_only_field_blank(self):
        """A field holding only whitespace is blank however it is encoded"""
        for value in (" ", "&#32;", "<![CDATA[ ]]>", "&#10;&#9;"):
            with self.subTest(value=value):
                xml = (
                    "<data>"
                    f"<species>{value}</species>"
                    "<circumference> 42 </circumference>"
                    "<meta>"
                    '<entity dataset="trees" create="1" id="a"/>'
                    "</meta>"
                    "</data>"
                )
                entity_node = get_meta_from_xml(xml, "entity")

                self.assertEqual(
                    get_entity_group_data(entity_node),
                    {"species": "", "circumference": " 42 "},
                )

    def test_cdata_value(self):
        """A field value stored as CDATA is returned"""
        xml = (
            "<data>"
            "<species><![CDATA[purpleheart]]></species>"
            "<meta>"
            '<entity dataset="trees" create="1" id="a"><label>1</label></entity>'
            "</meta>"
            "</data>"
        )
        entity_node = get_meta_from_xml(xml, "entity")

        self.assertEqual(
            get_entity_group_data(entity_node),
            {"species": "purpleheart"},
        )

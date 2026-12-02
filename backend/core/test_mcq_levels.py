from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import Category, JobYear, MCQ, Paper, Profile, Subscription, SubscriptionConfig
from .services import _entity_mcq_counts, mcq_levels_data, mcq_page
from .subscriptions import normalized_free_access


@override_settings(SECURE_SSL_REDIRECT=False)
class McqLevelAccessTests(TestCase):
    def setUp(self):
        self.category = Category.objects.create(id=501, name="General Knowledge")
        self.second_category = Category.objects.create(id=502, name="Computer Science")
        self.paper = Paper.objects.create(id=601, name="PPSC")
        self.year = JobYear.objects.create(id=701, name="2025", paper=self.paper)
        self.learner = User.objects.create_user(
            username="free-levels@example.com",
            email="free-levels@example.com",
            password="LearnerPass123",
        )
        Profile.objects.create(user=self.learner, role="user", country="Pakistan")
        self.config = SubscriptionConfig.get_solo()
        self.config.free_access = {
            "regular_levels": 10,
            "important_levels": 5,
            "category_levels": 1,
            "free_past_paper_ids": [],
            "free_pdf_ids": [],
        }
        self.config.updated_by = self.learner
        self.config.save(update_fields=["free_access", "updated_by"])

    def make_mcqs(self, start, count, category, important=False, year_ids=None):
        MCQ.objects.bulk_create([
            MCQ(
                id=ident,
                question=f"Question {ident}?",
                option1="A",
                option2="B",
                option3="C",
                option4="D",
                correct_answer="A",
                category=category,
                status="approved",
                important=important,
                job_year_ids=list(year_ids or []),
                country="Pakistan",
            )
            for ident in range(start, start + count)
        ])

    def test_free_plan_defaults_match_the_requested_allowances(self):
        self.assertEqual(
            normalized_free_access(self.config),
            {
                "regular_levels": 10,
                "important_levels": 5,
                "category_levels": 1,
                "free_past_paper_ids": [],
                "free_pdf_ids": [],
            },
        )

    def test_level_cards_do_not_build_the_full_free_mcq_id_set(self):
        with patch(
            "core.services.free_mcq_ids",
            side_effect=AssertionError("Level cards must not scan all free MCQ IDs."),
        ):
            data = mcq_levels_data(AnonymousUser(), country="Pakistan")

        self.assertEqual(data["regular"]["total_cards"], 0)
        self.assertEqual(data["important"]["total_cards"], 0)


    def test_regular_level_eleven_cannot_be_filled_by_free_category_questions(self):
        self.make_mcqs(1, 1001, self.category)
        self.make_mcqs(1002, 100, self.second_category)

        # The first level of each category is free, but that must not shift
        # those extra questions into a paid Regular MCQ level.
        response = mcq_page(
            self.learner,
            page=1,
            page_size=100,
            filters={
                "public": "1",
                "country": "Pakistan",
                "track": "regular",
                "level": "11",
            },
        )
        self.assertEqual(response["items"], [])
        self.assertTrue(response["premium_required"])

        free_level = mcq_page(
            self.learner,
            page=1,
            page_size=100,
            filters={
                "public": "1",
                "country": "Pakistan",
                "track": "regular",
                "level": "10",
            },
        )
        self.assertEqual(free_level["pageSize"], 10)
        self.assertEqual(len(free_level["items"]), 10)
        self.assertFalse(free_level["premium_required"])
        self.assertEqual(
            [row["id"] for row in free_level["items"]],
            list(range(901, 911)),
        )

    def test_category_first_level_is_free_and_second_level_is_premium(self):
        self.make_mcqs(2001, 101, self.category)
        data = mcq_levels_data(
            AnonymousUser(),
            country="Pakistan",
            category_id=self.category.id,
        )
        levels = data["category"]["levels"]
        self.assertEqual(len(levels), 2)
        self.assertFalse(levels[0]["premium"])
        self.assertTrue(levels[1]["premium"])

    def test_level_contains_100_questions_paged_ten_at_a_time(self):
        self.make_mcqs(5001, 205, self.category)
        self.make_mcqs(6001, 100, self.second_category)
        self.make_mcqs(6101, 100, self.second_category, important=True)

        def load(track, level, category=None, page=1):
            filters = {
                "public": "1",
                "country": "Pakistan",
                "track": track,
                "level": str(level),
            }
            if category is not None:
                filters["category"] = str(category.id)
            return mcq_page(
                AnonymousUser(),
                page=page,
                page_size=10,
                filters=filters,
            )

        regular_page_one = load("regular", 1)
        regular_page_two = load("regular", 1, page=2)
        regular_page_ten = load("regular", 1, page=10)
        next_regular_level = load("regular", 2)
        important_page = load("important", 1)
        category_page = load("category", 1, self.second_category)

        for response in (
            regular_page_one,
            regular_page_two,
            regular_page_ten,
            next_regular_level,
            important_page,
            category_page,
        ):
            self.assertEqual(response["pageSize"], 10)
            self.assertEqual(len(response["items"]), 10)

        self.assertEqual(
            [row["id"] for row in regular_page_one["items"]],
            list(range(5001, 5011)),
        )
        self.assertEqual(
            [row["id"] for row in regular_page_two["items"]],
            list(range(5011, 5021)),
        )
        self.assertEqual(
            [row["id"] for row in regular_page_ten["items"]],
            list(range(5091, 5101)),
        )
        self.assertFalse(regular_page_ten["hasNext"])
        self.assertEqual(
            [row["id"] for row in next_regular_level["items"]],
            list(range(5101, 5111)),
        )
        self.assertEqual(
            [row["id"] for row in important_page["items"]],
            list(range(6101, 6111)),
        )
        self.assertEqual(
            [row["id"] for row in category_page["items"]],
            list(range(6001, 6011)),
        )

    def test_past_paper_levels_are_premium_and_direct_api_is_blocked(self):
        self.make_mcqs(3001, 2, self.category, year_ids=[self.year.id])

        data = mcq_levels_data(
            AnonymousUser(),
            country="Pakistan",
            year_id=self.year.id,
        )
        levels = data["past_paper"]["levels"]
        self.assertEqual(len(levels), 1)
        self.assertTrue(levels[0]["premium"])

        blocked = mcq_page(
            AnonymousUser(),
            page=1,
            page_size=10,
            filters={"public": "1", "year": str(self.year.id)},
        )
        self.assertEqual(blocked["items"], [])
        self.assertTrue(blocked["premium_required"])


    def test_legacy_scalar_past_paper_ids_load_cards_levels_and_mcqs(self):
        # A few older imports stored one linked past-paper ID as a JSON scalar
        # instead of the current array format. That must not break public pages.
        MCQ.objects.create(
            id=3501,
            question="Legacy linked past-paper question?",
            option1="A",
            option2="B",
            option3="C",
            option4="D",
            correct_answer="A",
            category=self.category,
            paper_ids=self.paper.id,
            job_year_ids=self.year.id,
            country="Pakistan",
            status="approved",
        )

        # Also cover IDs stored as strings inside a modern JSON array.
        MCQ.objects.create(
            id=3502,
            question="Legacy string-linked past-paper question?",
            option1="A",
            option2="B",
            option3="C",
            option4="D",
            correct_answer="A",
            category=self.category,
            paper_ids=[str(self.paper.id)],
            job_year_ids=[str(self.year.id)],
            country="Pakistan",
            status="approved",
        )

        # This powers the Past Paper/year cards shown beneath an organization.
        self.assertEqual(
            _entity_mcq_counts(
                "years", [self.year.id], public_only=True, country="Pakistan"
            )[self.year.id],
            2,
        )

        # Both the public JSON endpoints used by the cards must stay healthy.
        years_response = self.client.get(
            f"/api/entities?type=years&scope=public&parent={self.paper.id}",
            secure=True,
        )
        self.assertEqual(years_response.status_code, 200, years_response.content.decode())
        self.assertEqual(years_response.json()["items"][0]["mcq_count"], 2)

        levels_response = self.client.get(
            f"/api/mcq-levels?year={self.year.id}", secure=True
        )
        self.assertEqual(levels_response.status_code, 200, levels_response.content.decode())
        self.assertEqual(levels_response.json()["past_paper"]["total_mcqs"], 2)

        # A malformed legacy scalar must not break the regular/important level API.
        track_response = self.client.get("/api/mcq-levels", secure=True)
        self.assertEqual(track_response.status_code, 200, track_response.content.decode())
        self.assertEqual(track_response.json()["regular"]["total_mcqs"], 2)

        # Premium learners must receive all linked questions in the requested level.
        paid = User.objects.create_user(
            username="legacy-paper-paid@example.com",
            email="legacy-paper-paid@example.com",
            password="LearnerPass123",
        )
        Profile.objects.create(user=paid, role="user", country="Pakistan")
        now = timezone.now()
        Subscription.objects.create(
            user=paid,
            plan="monthly",
            starts_at=now,
            ends_at=now + timedelta(days=30),
            is_active=True,
        )
        response = mcq_page(
            paid,
            page=1,
            page_size=10,
            filters={
                "public": "1",
                "country": "Pakistan",
                "year": str(self.year.id),
                "track": "past-paper",
                "level": "1",
            },
        )
        self.assertEqual([row["id"] for row in response["items"]], [3501, 3502])
        self.assertFalse(response["premium_required"])

    def test_paid_subscriber_can_access_past_paper_mcqs(self):
        self.make_mcqs(4001, 2, self.category, year_ids=[self.year.id])
        paid = User.objects.create_user(
            username="paid-levels@example.com",
            email="paid-levels@example.com",
            password="LearnerPass123",
        )
        Profile.objects.create(user=paid, role="user", country="Pakistan")
        now = timezone.now()
        Subscription.objects.create(
            user=paid,
            plan="monthly",
            starts_at=now,
            ends_at=now + timedelta(days=30),
            is_active=True,
        )

        response = mcq_page(
            paid,
            page=1,
            page_size=10,
            filters={
                "public": "1",
                "country": "Pakistan",
                "year": str(self.year.id),
                "track": "past-paper",
                "level": "1",
            },
        )
        self.assertEqual(len(response["items"]), 2)
        self.assertFalse(response["premium_required"])

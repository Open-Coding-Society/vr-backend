# This code was generated using Claude (Anthropic).
"""
Resources API for OCS VR (AP CSP week 16: ethical web scraping).

Sign in with /api/authenticate, then:

- POST /api/resources/sync   Admin or Teacher: scrape the public lesson page, save lessons not seen
                             before, return scraped_count and new_saved_count
- GET  /api/resources        every saved resource, newest first (any signed-in account)

A lesson is saved once: a row whose url already exists is skipped, so a second sync saves 0.
Manual requests are in api/resources.http; scripts/verify_resources.py checks every rule here.
"""
import requests
from flask import Blueprint
from flask_restful import Api, Resource

from api.authorize import token_required
from model import account_types
from model import resource_item
from model.resource_item import ResourceItem

resources_api = Blueprint('resources_api', __name__, url_prefix='/api/resources')
api = Api(resources_api)


class ResourcesAPI:

    class _Sync(Resource):
        @token_required(roles=account_types.staff_roles())
        def post(self):
            """Scrape the page, then save the lessons whose url is new."""
            try:
                items = scrape()
            except requests.RequestException as e:
                return {'message': f'Could not read the public page: {type(e).__name__}'}, 502
            new_saved_count = resource_item.save_unique_items(items)
            return {'source': resource_item.SOURCE_URL, 'scraped_count': len(items),
                    'new_saved_count': new_saved_count}, 200

    class _List(Resource):
        @token_required()
        def get(self):
            """Every saved resource, newest first."""
            items = ResourceItem.query.order_by(ResourceItem.created_at.desc(), ResourceItem.id.desc()).all()
            return [item.read() for item in items], 200

    api.add_resource(_Sync, '/sync')
    api.add_resource(_List, '')


# The name is looked up here at call time so a test can swap it for a fixed page.
scrape = resource_item.scrape_resources

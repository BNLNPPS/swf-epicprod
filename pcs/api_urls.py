from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .api_views import (
    PhysicsCategoryViewSet, PhysicsTagViewSet,
    EvgenTagViewSet, SimuTagViewSet, RecoTagViewSet, BackgroundTagViewSet,
    DatasetViewSet, ProdConfigViewSet, ProdTaskViewSet, QuestionnaireViewSet,
    prod_requests, prod_request_compose, prod_request_priority, prod_request_anchor, prod_request_samples,
    prodtask_priority,
    prod_request_convener_review, prod_request_issue, prod_request_revise,
    prod_request_delete,
    questionnaire_priority,
    campaigns_status,
    physics_configs_requestors,
    campaign_plan, plan_add_rows, plan_convener_recommendations, plan_create_drafts,
    plan_queue_rows,
    validation_v1_index,
    validation_sample_completion, validation_campaign_completion,
    validation_campaign_catalog, validation_results_receive,
    evgen_mark, evgen_register, pc_ingest_analyze, pc_ingest_accept,
    pc_ingest_request, pc_ingest_sweep_definitions, storage_listing,
    delivered_outputs_receive, stageout_log_grant,
    declared_window_enter, declared_window_withdraw,
    my_api_token,
)

router = DefaultRouter()
router.register(r'physics-categories', PhysicsCategoryViewSet, basename='physics-category')
router.register(r'physics-tags', PhysicsTagViewSet, basename='physics-tag')
router.register(r'evgen-tags', EvgenTagViewSet, basename='evgen-tag')
router.register(r'simu-tags', SimuTagViewSet, basename='simu-tag')
router.register(r'reco-tags', RecoTagViewSet, basename='reco-tag')
router.register(r'background-tags', BackgroundTagViewSet, basename='background-tag')
router.register(r'datasets', DatasetViewSet, basename='dataset')
router.register(r'questionnaires', QuestionnaireViewSet, basename='questionnaire')
router.register(r'prod-configs', ProdConfigViewSet, basename='prod-config')
router.register(r'prod-tasks', ProdTaskViewSet, basename='prod-task')

urlpatterns = [
    # Validation interface v1 (EPICPROD_VALIDATION.md § REST interface)
    path('v1/', validation_v1_index, name='validation_v1_index'),
    path('v1/samples/<str:sample>/completion/', validation_sample_completion,
         name='validation_sample_completion'),
    path('v1/campaigns/<str:campaign>/completion/',
         validation_campaign_completion,
         name='validation_campaign_completion'),
    path('v1/campaigns/<str:campaign>/catalog/', validation_campaign_catalog,
         name='validation_campaign_catalog'),
    path('v1/validation-results/', validation_results_receive,
         name='validation_results'),
    # Log upload grants for pilots (LOG_STAGEOUT_FALLBACK.md); open, under
    # the devcloud login wall's open v1 prefix
    path('v1/stageout/log-grant/', stageout_log_grant,
         name='stageout_log_grant'),
    path('prod-requests/compose/', prod_request_compose,
         name='prod_request_compose'),
    # The signed-in person's own API token (swf-monitor docs/AUTHORITY.md, Tokens)
    path('my-token/', my_api_token, name='my_api_token'),
    # The request list for programs (PCS_DATASET_REQUEST_WORKFLOW.md,
    # Reading it from a program)
    path('requests/', prod_requests, name='prod_requests'),
    path('requests/<int:pk>/priority/', prod_request_priority,
         name='prod_request_priority'),
    path('requests/<int:pk>/samples/', prod_request_samples,
         name='prod_request_samples'),
    path('requests/<int:pk>/anchor/', prod_request_anchor,
         name='prod_request_anchor'),
    path('requests/<int:pk>/convener-review/', prod_request_convener_review,
         name='prod_request_convener_review'),
    path('requests/<int:pk>/issue/', prod_request_issue,
         name='prod_request_issue'),
    path('requests/<int:pk>/revise/', prod_request_revise,
         name='prod_request_revise'),
    path('requests/<int:pk>/delete/', prod_request_delete,
         name='prod_request_delete'),
    path('task-priority/<int:pk>/', prodtask_priority,
         name='prodtask_priority'),
    path('questionnaires/<int:pk>/priority/', questionnaire_priority,
         name='questionnaire_priority'),
    path('campaigns/status/', campaigns_status, name='campaigns_status'),
    # A campaign's plan for programs (CONTINUOUS_PRODUCTION.md, Reading the
    # plan from a program)
    path('plan/', campaign_plan, name='campaign_plan'),
    path('plan/convener-recommendations/', plan_convener_recommendations,
         name='plan_convener_recommendations'),
    path('plan/add/', plan_add_rows, name='plan_add_rows'),
    path('plan/create-drafts/', plan_create_drafts, name='plan_create_drafts'),
    path('plan/queue/', plan_queue_rows, name='plan_queue_rows'),
    path('physics-configs/requestors/', physics_configs_requestors,
         name='physics_configs_requestors'),
    path('evgen/marks/', evgen_mark, name='evgen_mark'),
    path('evgen/register/', evgen_register, name='evgen_register'),
    path('ingest/analyze/', pc_ingest_analyze, name='pc_ingest_analyze'),
    path('ingest/accept/', pc_ingest_accept, name='pc_ingest_accept'),
    path('ingest/request/', pc_ingest_request, name='pc_ingest_request'),
    path('ingest/sweep-definitions/', pc_ingest_sweep_definitions,
         name='pc_ingest_sweep_definitions'),
    # Storage record listings (STORAGE.md § Retrieval)
    path('storage/<str:listing>/', storage_listing, name='storage_listing'),
    # What a task's jobs delivered, from the payload's own reports
    # (RUCIO_RESILIENCE.md, Measure 3): the authority record, and the
    # registrar's worklist in its pending rows.
    path('outputs/', delivered_outputs_receive, name='delivered_outputs'),
    path('declared/windows/', declared_window_enter, name='declared_window_enter'),
    path('declared/windows/withdraw/', declared_window_withdraw,
         name='declared_window_withdraw'),
    path('', include(router.urls)),
]

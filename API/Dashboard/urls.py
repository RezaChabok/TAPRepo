from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard-home"),
    path("workspaces/", views.workspace_picker, name="dashboard-workspaces"),
    path("engagements/<int:engagement_id>/scope/new/", views.scope_create, name="dashboard-scope-create"),
    path("engagements/<int:engagement_id>/scope/<int:link_id>/edit/", views.scope_edit, name="dashboard-scope-edit"),
    path("artifacts/<int:pk>/download/", views.artifact_download, name="dashboard-artifact-download"),
    path("vih/", views.module_list, {"module": "vih"}, name="dashboard-vih"),
    path("<slug:module>/new/", views.module_create, name="dashboard-create"),
    path("<slug:module>/<int:pk>/edit/", views.module_edit, name="dashboard-edit"),
    path("<slug:module>/<int:pk>/", views.module_detail, name="dashboard-detail"),
    path("<slug:module>/", views.module_list, name="dashboard-module"),
]

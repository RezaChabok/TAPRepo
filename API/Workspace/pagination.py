from rest_framework.pagination import LimitOffsetPagination


class WorkspacePagination(LimitOffsetPagination):
    default_limit = 50
    max_limit = 100

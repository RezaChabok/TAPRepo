from rest_framework import serializers


class VihStoreStatusSerializer(serializers.Serializer):
    configured = serializers.BooleanField()
    available = serializers.BooleanField()
    tweets = serializers.IntegerField(required=False)
    posts = serializers.IntegerField(required=False)
    articles = serializers.IntegerField(required=False)
    chunks = serializers.IntegerField(required=False)


class VihSummarySerializer(serializers.Serializer):
    feed = VihStoreStatusSerializer()
    rag = VihStoreStatusSerializer()


class VihTweetSerializer(serializers.Serializer):
    id = serializers.CharField()
    text = serializers.CharField(allow_blank=True)
    url = serializers.URLField()


class VihPostSerializer(serializers.Serializer):
    url = serializers.URLField(allow_blank=True)
    title = serializers.CharField(allow_blank=True)


class VihFeedPageSerializer(serializers.Serializer):
    count = serializers.IntegerField()
    limit = serializers.IntegerField()
    offset = serializers.IntegerField()
    next_offset = serializers.IntegerField(allow_null=True)
    previous_offset = serializers.IntegerField(allow_null=True)
    results = serializers.ListField(child=serializers.DictField())


class VihTweetPageSerializer(VihFeedPageSerializer):
    results = VihTweetSerializer(many=True)


class VihPostPageSerializer(VihFeedPageSerializer):
    results = VihPostSerializer(many=True)


class VihRAGHitSerializer(serializers.Serializer):
    record_sha256 = serializers.CharField(required=False)
    article_id = serializers.CharField()
    chunk_id = serializers.CharField()
    chunker_version = serializers.CharField()
    citation = serializers.CharField()
    title = serializers.CharField()
    source = serializers.CharField()
    published_at = serializers.CharField(allow_blank=True)
    url = serializers.URLField(allow_blank=True)
    excerpt = serializers.CharField()
    char_start = serializers.IntegerField()
    char_end = serializers.IntegerField()
    score = serializers.FloatField()


class VihRAGResponseSerializer(serializers.Serializer):
    query = serializers.CharField()
    count = serializers.IntegerField()
    results = VihRAGHitSerializer(many=True)


class VihRAGExportChunkSerializer(serializers.Serializer):
    chunk_id = serializers.CharField()
    chunker_version = serializers.CharField()
    ordinal = serializers.IntegerField()
    char_start = serializers.IntegerField()
    char_end = serializers.IntegerField()
    text = serializers.CharField()


class VihRAGExportArticleSerializer(serializers.Serializer):
    article_id = serializers.CharField()
    record_sha256 = serializers.CharField()
    chunker_version = serializers.CharField()
    title = serializers.CharField()
    source = serializers.CharField()
    url = serializers.URLField(max_length=2048)
    published_at = serializers.CharField(allow_blank=True)
    updated_at = serializers.DateTimeField()
    chunks = VihRAGExportChunkSerializer(many=True)


class VihRAGExportPageSerializer(serializers.Serializer):
    result_count = serializers.IntegerField()
    limit = serializers.IntegerField()
    exported_at = serializers.DateTimeField()
    next_cursor = serializers.CharField(allow_null=True)
    results = VihRAGExportArticleSerializer(many=True)

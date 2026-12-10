"""
A folder of files at the counter (10 Dec 2026): jobs/services/bulk_files.py.

POST /api/v1/jobs/files/count/   one file (multipart 'file'): its pages, its colour pages and a token
POST /api/v1/jobs/files/quote/   {rows: [{token, mode, copies, bw_service, colour_service, pages}]}

One file a request, so each row fills in as soon as its file is counted
and a slow Word file never holds up the rest.
"""
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView


def _branch(user):
    return getattr(user, 'branch', None)


class BulkFileCountView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser]

    def post(self, request):
        from apps.jobs.services import bulk_files

        if _branch(request.user) is None and not request.user.is_superuser:
            return Response({'detail': 'Only staff at a branch can count files.'}, status=status.HTTP_403_FORBIDDEN)
        upload = request.FILES.get('file')
        if not upload:
            return Response({'detail': 'No file was sent.'}, status=status.HTTP_400_BAD_REQUEST)
        name = upload.name or 'file'
        if upload.size > bulk_files.MAX_BYTES:
            return Response({'detail': f'{name} is over 100 MB. Add it as its own item.', 'name': name},
                            status=status.HTTP_400_BAD_REQUEST)
        content = upload.read()
        try:
            found = bulk_files.count(content, name, upload.content_type or '')
        except bulk_files.Unreadable as problem:
            return Response({'detail': str(problem), 'name': name}, status=status.HTTP_400_BAD_REQUEST)
        staged, token = bulk_files.hold(content, name, upload.content_type or '', found)
        return Response({
            'name': name,
            'kind': found['kind'],
            'pages': found['pages'],
            'colour': found['colour'],
            'ask': found['ask'],
            'token': token,
        })


class BulkFileQuoteView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from apps.jobs.services import bulk_files

        branch = _branch(request.user)
        if branch is None:
            return Response({'detail': 'Only staff at a branch can price files.'}, status=status.HTTP_403_FORBIDDEN)
        rows = request.data.get('rows')
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            return Response({'detail': 'No files to price.'}, status=status.HTTP_400_BAD_REQUEST)
        if len(rows) > 200:
            return Response({'detail': 'That is more than 200 files. Split them into two jobs.'},
                            status=status.HTTP_400_BAD_REQUEST)
        return Response(bulk_files.quote(rows, branch))

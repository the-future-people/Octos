from django.urls import path
from . import views
from .whatsapp_webhook import WhatsAppWebhookView

urlpatterns = [
    # Conversations
    path('', views.ConversationListView.as_view(), name='conversation-list'),
    path('counts/', views.InboxCountsView.as_view(), name='inbox-counts'),
    path('messages/<int:pk>/file/', views.MessageFileView.as_view(), name='message-file'),
    path('messages/<int:pk>/opened/', views.MessageOpenedView.as_view(), name='message-opened'),
    path('messages/<int:pk>/keep/', views.MessageKeepView.as_view(), name='message-keep'),
    path('quote/services/', views.QuoteServicesView.as_view(), name='quote-services'),
    path('<int:pk>/quote/price/', views.ConversationQuotePriceView.as_view(), name='conversation-quote-price'),
    path('<int:pk>/quote/send/', views.ConversationQuoteSendView.as_view(), name='conversation-quote-send'),
    path('<int:pk>/quote/for/', views.ConversationQuoteForView.as_view(), name='conversation-quote-for'),
    path('<int:pk>/files/', views.ConversationFilesView.as_view(), name='conversation-files'),
    path('<int:pk>/files/delete/', views.ConversationFilesDeleteView.as_view(), name='conversation-files-delete'),
    path('<int:pk>/files/unlock/', views.ConversationFilesUnlockView.as_view(), name='conversation-files-unlock'),
    path('start/', views.ConversationStartView.as_view(), name='conversation-start'),
    path('<int:pk>/', views.ConversationDetailView.as_view(), name='conversation-detail'),
    path('<int:pk>/reply/', views.ConversationReplyView.as_view(), name='conversation-reply'),
    path('<int:pk>/assign/', views.ConversationAssignView.as_view(), name='conversation-assign'),
    path('<int:pk>/resolve/', views.ConversationResolveView.as_view(), name='conversation-resolve'),
    path('<int:pk>/link-job/', views.ConversationLinkJobView.as_view(), name='conversation-link-job'),
    path('arrivals/', views.ArrivalsView.as_view(), name='communications-arrivals'),
    path('<int:pk>/customer/', views.ChatCustomerView.as_view(), name='conversation-customer'),
    path('<int:pk>/take-over/', views.ConversationTakeOverView.as_view(), name='conversation-take-over'),
    path('<int:pk>/hand-back/', views.ConversationHandBackView.as_view(), name='conversation-hand-back'),
    path('<int:pk>/at-counter/', views.ConversationAtCounterView.as_view(), name='conversation-at-counter'),
    path('<int:pk>/link-customer/', views.ConversationLinkCustomerView.as_view(), name='conversation-link-customer'),
    path('<int:pk>/photos-pdf/', views.ConversationPhotosPdfView.as_view(), name='conversation-photos-pdf'),
    path('<int:pk>/link-job/', views.ConversationLinkJobView.as_view(), name='conversation-link-job'),

    # Webhooks
    path('webhook/whatsapp/', WhatsAppWebhookView.as_view(), name='webhook-whatsapp'),
]
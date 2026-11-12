"""
django-helpdesk 演示项目的 URL 配置。
urlpatterns 将网址映射到视图。详情：https://docs.djangoproject.com/en/1.10/topics/http/urls/
原始示例使用旧版 url() 写法：
函数视图：from my_app import views；url(r'^$', views.home, name='home')。
类视图：from other_app.views import Home；url(r'^$', Home.as_view(), name='home')。
接入子路由：from django.conf.urls import url, include；url(r'^blog/', include('blog.urls'))。
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

# 下方 static() 辅助函数仅在 DEBUG 开启的开发环境中生效。正式部署应单独配置媒体文件服务，详情见下方文档。
# https://docs.djangoproject.com/en/1.10/howto/static-files/

urlpatterns = [
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("", include("helpdesk.urls", namespace="helpdesk")),
    path("api/auth/", include("rest_framework.urls", namespace="rest_framework")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

"""视频站文档同源反代：预签名地址 → 站点相对路径。

背景：learn.ztyyx.cn 的 PDF 阅读器 (pdf.js) 跨域取 OSS，一旦桶 CORS 漏配域名
就整章打不开。改成站点同源反代后，Backend 只回 `/oss/<object_key>?<签名>`，
前端 mediaUrl() 补上 `/videoweb` 前缀，由视频站 nginx 反代到 OSS。
"""

from app.services.videoweb_site import document_proxy_path


def test_strips_oss_host_but_keeps_signed_query():
    url = (
        "https://materials-20260909-1.oss-cn-chengdu.aliyuncs.com"
        "/course/inst/chapters/a.pdf"
        "?OSSAccessKeyId=AK&Expires=1700000000&Signature=abc%2Fdef"
        "&response-content-disposition=inline"
    )
    assert document_proxy_path(url) == (
        "/oss/course/inst/chapters/a.pdf"
        "?OSSAccessKeyId=AK&Expires=1700000000&Signature=abc%2Fdef"
        "&response-content-disposition=inline"
    )


def test_keeps_path_only_url_without_query():
    assert (
        document_proxy_path("https://oss.example.com/course/x.mp4") == "/oss/course/x.mp4"
    )


def test_leaves_non_http_urls_untouched():
    assert document_proxy_path("/media/local.pdf") == "/media/local.pdf"
    assert document_proxy_path("data:application/pdf;base64,AAA") == (
        "data:application/pdf;base64,AAA"
    )

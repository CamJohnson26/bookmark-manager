import unittest

from bookmark_library.page_parser.get_text_from_html import get_article_text_from_html


class ArticleTextTests(unittest.TestCase):
    def test_prefers_single_article_and_keeps_inline_text(self):
        html = ('<nav>Menu</nav><main><p>Sidebar</p><article><h1>Title</h1>'
                '<p>Text with <a>an inline link</a>.</p><p>Last paragraph.</p>'
                '<script>Not article text</script></article></main>')
        self.assertEqual(get_article_text_from_html(html), 'Title\nText with an inline link.\nLast paragraph.')

    def test_multiple_articles_fall_back_to_main(self):
        html = ('<p>Outside main</p><main><article><p>First.</p></article>'
                '<article><p>Second.</p></article></main>')
        self.assertEqual(get_article_text_from_html(html), 'First.\nSecond.')

    def test_falls_back_to_body_for_empty_main_and_plain_text(self):
        self.assertEqual(get_article_text_from_html('<main><nav>Menu</nav></main><p>Text</p>'), 'Text')
        self.assertEqual(get_article_text_from_html('Plain text'), 'Plain text')
        self.assertEqual(get_article_text_from_html('<nav>Menu</nav>'), '')

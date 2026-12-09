from bs4 import BeautifulSoup
import re


def get_text_from_html(html):
    soup = BeautifulSoup(html, features="lxml")
    text = soup.get_text().split('\n')
    text = '\n'.join(filter(lambda x: not re.match(r'^\s*$', x), text))
    return text


def get_article_text_from_html(html):
    """Prefer an unambiguous semantic article, with main/body fallbacks."""
    soup = BeautifulSoup(html, features="lxml")
    for element in soup.find_all(["script", "style", "template", "nav"]):
        element.decompose()

    mains = soup.find_all("main")
    main = mains[0] if len(mains) == 1 else None
    container = main or soup.body or soup
    articles = container.find_all("article")
    candidates = articles if len(articles) == 1 else []
    candidates.append(container)
    if main is not None:
        candidates.append(soup.body or soup)

    # Keep inline text together, but separate paragraphs even when the HTML is
    # minified. Newlines give the chunker sensible boundaries.
    for element in soup.find_all(["p", "div", "section", "li", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "br", "tr"]):
        if element.name != "br":
            element.insert_before("\n")
        element.insert_after("\n")
    for candidate in candidates:
        text = "\n".join(line.rstrip() for line in candidate.get_text().splitlines() if line.strip()).strip()
        if text:
            return text
    return ""

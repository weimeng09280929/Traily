"""Bounded readers for explicitly enabled, curated official publication pages.

User supplied URLs are links only. This is deliberately not a general crawler.
"""
import html
from html.parser import HTMLParser
import re
from urllib.parse import urljoin

PUBLICATION_SOURCES = {
    'nisl': 'https://netsec.ccert.edu.cn/chs/publications/',
    'seclab': 'https://seclab.cs.ucsb.edu/publications/',
}

class Text(HTMLParser):
    def __init__(self):
        super().__init__();self.parts=[]
    def handle_data(self,data):self.parts.append(data)

def plain(value):
    p=Text();p.feed(value);return ' '.join(' '.join(p.parts).split())

def canonical_venue(value):
    # These full-name expansions are curated source labels, never fuzzy substrings.
    mapping={'CCS':'ACM SIGSAC Conference on Computer and Communications Security',
             'NDSS':'Network and Distributed System Security Symposium',
             'USENIX Security':'USENIX Security Symposium',
             'IEEE S&P':'IEEE Symposium on Security and Privacy'}
    if value in mapping:return mapping[value]
    if not re.search('workshop|companion|satellite',value,re.I) and re.match(r'Proceedings of the \d{4} ACM SIGSAC Conference on Computer and Communications Security \(CCS',value):
        return mapping['CCS']
    return value

def parse_publications(key,source):
    url=PUBLICATION_SOURCES[key];works=[]
    if key=='nisl':
        for article in re.findall(r'<article\b.*?</article>',source,re.S):
            title=re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',article,re.S)
            meta=re.findall(r'<p class="page__meta"[^>]*>(.*?)</p>',article,re.S)
            if not title or len(meta)<2:continue
            venue=re.search(r'<i>(.*?)</i>',meta[0]);year=re.search(r'\b(20\d{2}|19\d{2})\b',plain(meta[0]))
            if not venue or not year:continue
            rawvenue=plain(venue[1]);authors=[s.strip(' .') for s in plain(meta[1]).split(' , ') if s.strip(' .')]
            works.append(dict(title=plain(title[2]),authors=authors,year=int(year[1]),venue=canonical_venue(rawvenue),
                venue_as_listed=rawvenue,work_type='proceedings-article' if rawvenue in ('CCS','NDSS','USENIX Security','IEEE S&P') else 'article',doi='',source_url=urljoin(url,title[1].strip()),provider='实验室官网',
                relation_url=url,relation_excerpt=plain(title[2])+' · '+plain(meta[1])))
    else:
        for item in re.split(r'<li id=publication-',source)[1:]:
            item=item.split('</li>',1)[0]
            title=re.search(r'<a\b[^>]*class=title[^>]*>(.*?)</a>',item,re.S)
            venue=re.search(r'<span class=venue>(.*?)</span>',item,re.S)
            year=re.search(r'year\s*=\s*\{(\d{4})\}',item)
            link=re.search(r'<a href=([^ >]+)[^>]*class=title',item)
            authors=re.findall(r'<author>(.*?)</author>',item,re.S)
            if not all((title,venue,year,link,authors)):continue
            # The DOI is from the work's own BibTeX url, never an artifact DOI.
            doi=re.search(r'url\s*=\s*\{https://doi.org/([^}]+)\}',item)
            rawvenue=re.sub(r',\s*[^,]*\d{4}$','',plain(venue[1]))
            works.append(dict(title=plain(title[1]),authors=[plain(a) for a in authors],year=int(year[1]),venue=canonical_venue(rawvenue),
                venue_as_listed=rawvenue,work_type='journal-article' if '@article' in item else 'proceedings-article' if '@inproceedings' in item else 'article',doi=html.unescape(doi[1]) if doi else '',
                source_url=urljoin(url,link[1].strip('"\'')),provider='实验室官网',relation_url=url,
                relation_excerpt=plain(title[1])+' · '+', '.join(plain(a) for a in authors)))
    if len(works)<2:raise ValueError('来源结构改变或没有足够作品，保留上次成功结果')
    return works[:200]

def refresh_publications(key):
    import os
    if os.environ.get('SRA_ALLOW_DISCOVERY_SOURCES')!='1':
        raise ValueError('未启用团队网页刷新；当前为本地快照。可使用独立 AllowDiscovery 开关，不扩大 AllowBibliography。')
    from core.tools.http import http_get
    response=http_get(PUBLICATION_SOURCES[key],timeout=12,max_bytes=2*1024*1024)
    response.raise_for_status()
    return parse_publications(key,response.content.decode('utf-8'))

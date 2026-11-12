# django-helpdesk 的文档构建配置，由 sphinx-quickstart 于 2011-02-04 00:19:32 创建。
#
# 此文件执行时，当前工作目录设为文件所在目录。
#
# 这个自动生成的文件没有列出全部可用配置项。
#
# 所有配置项都有默认值；被注释的配置用于展示默认值。


# 若扩展或 autodoc 需要的模块位于其他目录，在此添加到 sys.path；相对文档根目录的路径应使用 os.path.abspath 转为绝对路径。
# sys.path.insert(0, os.path.abspath('.'))

from pathlib import Path
import tomllib

here = Path(__file__).parent.resolve()

# 项目基本信息

with (here / ".." / "pyproject.toml").open("rb") as fp:
    pyproject_toml_data = tomllib.load(fp)

project = pyproject_toml_data["project"]["name"]

# 通用配置

# 若文档需要最低 Sphinx 版本，在此指定。
# needs_sphinx = '1.0'

# 以字符串形式添加 Sphinx 扩展模块名，可以是 sphinx.ext.* 内置扩展或自定义扩展。
extensions = []

# 添加模板目录路径，相对于当前目录。
templates_path = ["_templates"]

# 源文件扩展名。
source_suffix = ".rst"

# 源文件编码。
# source_encoding = 'utf-8-sig'

# 目录树的主文档。
master_doc = "index"

# 项目基本信息。
copyright = "2011-2026, Django-helpdesk Contributors"

# 文档对应的项目版本，替换 |version| 和 |release|，也用于生成文档的其他位置。
#
# 简短的 X.Y 版本号。
version = pyproject_toml_data["project"]["version"]
# 完整版本号，包括 alpha、beta、rc 标记。
release = version


# Sphinx 自动生成内容使用的语言，支持列表见其文档。
language = "en"

# 替换 |today| 有两种方式：为 today 设置有效值时，直接使用该值。
# today = ''
# 否则以 today_fmt 为格式调用 strftime。
# today_fmt = '%B %d, %Y'

# 查找源文件时忽略的文件和目录匹配模式，相对于源目录。
exclude_patterns = [
    ".venv",
    "_build",
]

# 所有文档中 `text` 形式标记所用的默认 reST 角色。
# default_role = None

# 设为真时，为 :func: 等交叉引用文字追加括号 ()。
# add_function_parentheses = True

# 设为真时，在函数等描述单元的标题前加上当前模块名。
# add_module_names = True

# 设为真时，输出 sectionauthor 和 moduleauthor 指令；默认忽略它们。
# show_authors = False

# 语法高亮使用的 Pygments 样式名。
pygments_style = "sphinx"

# 模块索引排序时忽略的名称前缀。
# modindex_common_prefix = []


# HTML 输出选项

# HTML 和 HTML Help 页面使用的主题，内置主题列表见文档。
html_theme = "furo"

# 主题专用选项，用于进一步调整外观；各主题支持的选项见文档。
html_theme_options = {
    "source_repository": "https://github.com/django-helpdesk/django-helpdesk",
    "source_branch": "main",
    "source_directory": "docs/",
    "top_of_page_buttons": ["view", "edit"],
    "dark_css_variables": {
        "admonition-font-size": "100%",
        "admonition-title-font-size": "100%",
    },
    "light_css_variables": {
        "admonition-font-size": "100%",
        "admonition-title-font-size": "100%",
    },
}

# 自定义主题所在目录，相对于当前目录。
# html_theme_path = []

# 这组 Sphinx 文档的名称；为 None 时使用默认名称。
# 默认形式为 <project> v<release> documentation。
# html_title = None

# 导航栏中的简短标题，默认与 html_title 相同。
html_short_title = pyproject_toml_data["project"]["name"]


# 侧栏顶部图片的文件名，相对于当前目录。
html_logo = "_static/logo.avif"

# 文档网站图标文件，位于静态路径中；应为 16×16 或 32×32 像素的 .ico 文件。
html_favicon = "_static/logo.ico"

# 自定义静态文件目录，相对于当前目录；在内置资源之后复制，因此同名 default.css 会覆盖内置文件。
html_static_path = ["_static"]

# 非空时，按指定 strftime 格式在每页底部显示最后更新时间。
# html_last_updated_fmt = '%b %d, %Y'

# 设为真时，用 SmartyPants 将引号和破折号转换为适当的排版实体。
# html_use_smartypants = True

# 自定义侧栏模板：文档名到模板名的映射。
# html_sidebars = {}

# 需要额外渲染的页面：页面名到模板名的映射。
# html_additional_pages = {}

# 设为假时，不生成模块索引。
html_domain_indices = True

# 设为假时，不生成索引。
html_use_index = True

# 设为真时，为每个字母分别生成索引页。
html_split_index = False

# 设为真时，在页面中添加 reST 源码链接。
# html_show_sourcelink = True

# 设为真时，在 HTML 页脚显示 Created using Sphinx，默认开启。
# html_show_sphinx = True

# 设为真时，在 HTML 页脚显示版权信息，默认开启。
# html_show_copyright = True

# 设为真时，输出 OpenSearch 描述文件，各页面添加对应的 link 标签；选项值必须是生成后 HTML 网站的基础 URL。
# html_use_opensearch = ''

# HTML 输出文件的扩展名，例如 .xhtml。
# html_file_suffix = None

# HTML Help 构建器的输出基础文件名。
htmlhelp_basename = "django-helpdeskdoc"


# EPUB 输出选项

# EPUB 没有侧栏和网站图标，不会引用这些标志图片；将其排除在归档外，避免不支持的媒体格式触发 Sphinx 警告。
epub_exclude_files = [
    "_static/logo.avif",
    "_static/logo.ico",
]


# LaTeX 输出选项

# 纸张尺寸：letter 或 a4。
# latex_paper_size = 'letter'

# 字号：10pt、11pt 或 12pt。
# latex_font_size = '10pt'

# 将文档树组织为 LaTeX 文件；元组依次为：起始源文件、目标名称、标题、作者、文档类（howto/manual）。
latex_documents = [
    (
        "index",
        "django-helpdesk.tex",
        "django-helpdesk Documentation",
        "django-helpdesk Contributors",
        "manual",
    ),
]

# 标题页顶部图片的文件名，相对于当前目录。
# latex_logo = None

# manual 文档中，设为真则顶级标题使用 part，而不是 chapter。
# latex_use_parts = False

# 设为真时，在内部链接后显示页码引用。
# latex_show_pagerefs = False

# 设为真时，在外部链接后显示 URL。
# latex_show_urls = False

# LaTeX 导言区的附加内容。
# latex_preamble = ''

# 作为附录追加到所有手册的文档。
# latex_appendices = []

# 设为假时，不生成模块索引。
# latex_domain_indices = True


# 手册页输出选项

# 每个手册页对应一个元组：起始源文件、名称、说明、作者列表、手册章节编号。
man_pages = [
    (
        "index",
        "django-helpdesk",
        "django-helpdesk Documentation",
        ["django-helpdesk Contributors"],
        1,
    )
]


# 自定义对象类型


def setup(app):
    # django-helpdesk 设置位于部署者的 settings.py，而非某个 Python 域模块。注册独立对象类型，为每项设置生成锚点和索引，并使 :setting:`NAME` 交叉引用可被构建器解析。
    app.add_object_type(
        "setting",
        "setting",
        objname="django-helpdesk setting",
        indextemplate="pair: %s; setting",
    )

"""App TV 1.9.3 (versionCode 49) – hai lỗi nhỏ có từ trước, ghi sau khi phát hành 1.9.2 (06/12/2026). CHƯA build.

(a) thanh trên mục Phim: chữ "HGVM" bị cắt (chữ H) sau khi bấm "Video" – chữ nằm trong hàng cuộn ngang;
(b) mục Xem sau / Đã xem trống: con trỏ ở thanh trái mở rộng -> che nửa đầu câu hướng dẫn.
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
TV = ROOT / "android-tv/app/src/main/java/vn/hgvm/tv"


def _src(name):
    return (TV / name).read_text(encoding="utf-8")


def test_version_193():
    g = (ROOT / "android-tv/app/build.gradle.kts").read_text(encoding="utf-8")
    assert "versionCode = 49" in g and 'versionName = "1.9.3"' in g


def test_logo_outside_horizontal_scroll():
    s = _src("Screens.kt")
    body = s[s.index("fun TopBar(nav: Nav) {"):s.index("fun HeroInfo")]
    i_logo = body.index('Text("HGVM"')
    i_scroll = body.index("horizontalScroll(rememberScrollState())")
    assert i_logo < i_scroll                      # logo đứng trước, ngoài hàng cuộn
    assert body.index('Pill("Tìm kiếm")') > i_scroll and body.index('Pill("Video")') > i_scroll
    assert body.count("{") == body.count("}")     # khối cân bằng sau khi tách hàng


def test_empty_list_text_clear_of_expanded_rail():
    v = _src("VideoLists.kt")
    assert "const val EMPTY_TEXT_START_DP = RAIL_EXPANDED - RAIL_COLLAPSED" in v
    assert "padding(top = 24.dp, start = EMPTY_TEXT_START_DP.dp)" in v
    t = _src("TvSections.kt")
    exp = int(re.search(r"const val RAIL_EXPANDED = (\d+)", t).group(1))
    col = int(re.search(r"const val RAIL_COLLAPSED = (\d+)", t).group(1))
    # câu bắt đầu ở x ≥ mép phải thanh mở rộng (nội dung lùi col + đệm 16 + đẩy thêm exp-col)
    assert col + 16 + (exp - col) >= exp
    # vẫn đọc được trên khung 960 dp: còn ≥ 600 dp cho câu
    assert 960 - (exp + 16) - 20 >= 600

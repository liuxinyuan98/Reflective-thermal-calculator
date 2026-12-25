#!/usr/bin/env python3
"""反射隔热涂料等效热阻计算（与网页计算器同源）。

标准：
  JGJ/T 359-2015  附录 B.0.1 污染修正、表 C.0.1 / C.0.2 查表
  DBJ 13-62-2019  表 4.1.14 当量附加热阻、附录 H.0.1 污染修正
  GB 50176-2016   Ri = 0.11、Re = 0.04；附录 A 表 A.0.1 / A.0.2 热工设计区属

模式：
  full     默认，完整计算（中间量 + 查表 + 折算 + 结论）
  precalc  仅中间量（TSR、污染修正 ρc、墙体 ΣR / K），不查表；用于用户上传了
           本技能未内置的地方标准、需按原文人工取值的情形

构造层：
  每层给 name + thickness_mm；缺厚度但给了热阻 r（m²·K/W）时，按
  δ = r × λ × α × 1000 反推厚度，并在 layers[].derived、计算书与 HTML 中标注「反推」。

气候区：
  可给 zone（夏热冬冷 / 夏热冬暖(北区) / 夏热冬暖(南区)），也可给 city，
  脚本按 GB 50176-2016 附录 A 判定二级区属，再映射到查表气候区。

用法：
  python calculate.py --input case.json
  python calculate.py --json '{"standard":"JGJ/T 359-2015", ...}'
  python calculate.py < case.json
  python calculate.py --input case.json --html-out 计算书.html
  python calculate.py --list-standards
  python calculate.py --list-materials
  python calculate.py --lookup-city 湖州

默认不写任何文件；加 --html-out <路径> 时只写这一个自包含 HTML 计算书。
不联网。结果以 JSON 打印到 stdout。输入按 UTF-8 读取（带 BOM 也可），输出一律 UTF-8。
"""

from __future__ import annotations

import argparse
import html as _html
import json
import math
import os
import sys
from datetime import date

RI = 0.11
RE = 0.04
R_SURF = RI + RE

STD_JGJ = "JGJ/T 359-2015"
STD_FJ = "DBJ 13-62-2019 福建"

STANDARDS = {
    STD_JGJ: {
        "name": "JGJ/T 359-2015 建筑反射隔热涂料应用技术规程",
        "scope": "全国；适用于夏热冬冷、夏热冬暖（北区、南区）的外墙与屋面",
        "needs_zone": True,
        "needs_wall": True,
        "elements": ["外墙", "屋面"],
    },
    STD_FJ: {
        "name": "DBJ 13-62-2019 福建省居住建筑节能设计标准",
        "scope": "仅福建省新建、扩建、改建居住建筑；只看 ρ′，不分 K 档",
        "needs_zone": False,
        "needs_wall": False,
        "elements": ["外墙"],
    },
}

ZONE_ALIASES = {
    "夏热冬冷": "夏热冬冷",
    "夏热冬冷地区": "夏热冬冷",
    "夏热冬暖(北区)": "夏热冬暖(北区)",
    "夏热冬暖（北区）": "夏热冬暖(北区)",
    "夏热冬暖北区": "夏热冬暖(北区)",
    "北区": "夏热冬暖(北区)",
    "夏热冬暖(南区)": "夏热冬暖(南区)",
    "夏热冬暖（南区）": "夏热冬暖(南区)",
    "夏热冬暖南区": "夏热冬暖(南区)",
    "南区": "夏热冬暖(南区)",
}

ZONES = ["夏热冬冷", "夏热冬暖(北区)", "夏热冬暖(南区)"]

# 表 C.0.1 外墙：气候区 -> [(K下限, K上限, [ρc 四档 Req])]
TABLE_C01 = {
    "夏热冬冷": [
        (1.2, 1.5, (0.19, 0.16, 0.12, 0.07)),
        (1.0, 1.2, (0.24, 0.20, 0.15, 0.09)),
        (0.7, 1.0, (0.28, 0.23, 0.18, 0.11)),
        (0.0, 0.7, (0.40, 0.34, 0.25, 0.16)),
    ],
    "夏热冬暖(北区)": [
        (2.0, 2.5, (0.17, 0.13, 0.07, 0.04)),
        (1.5, 2.0, (0.21, 0.17, 0.09, 0.06)),
        (0.7, 1.5, (0.29, 0.22, 0.12, 0.07)),
        (0.0, 0.7, (0.61, 0.48, 0.25, 0.16)),
    ],
    "夏热冬暖(南区)": [
        (2.0, 2.5, (0.27, 0.17, 0.10, 0.04)),
        (1.5, 2.0, (0.33, 0.21, 0.13, 0.06)),
        (0.7, 1.5, (0.44, 0.29, 0.17, 0.07)),
        (0.0, 0.7, (0.95, 0.61, 0.36, 0.16)),
    ],
}

# 表 C.0.2 屋面
TABLE_C02 = {
    "夏热冬冷": [
        (0.8, 1.0, (0.43, 0.33, 0.25, 0.18)),
        (0.6, 0.8, (0.54, 0.42, 0.31, 0.22)),
        (0.4, 0.6, (0.71, 0.56, 0.42, 0.29)),
        (0.0, 0.4, (1.07, 0.83, 0.63, 0.44)),
    ],
    "夏热冬暖(北区)": [
        (0.8, 1.0, (0.67, 0.43, 0.25, 0.18)),
        (0.6, 0.8, (0.83, 0.54, 0.31, 0.22)),
        (0.4, 0.6, (1.11, 0.71, 0.42, 0.29)),
        (0.0, 0.4, (1.67, 1.07, 0.63, 0.44)),
    ],
    "夏热冬暖(南区)": [
        (0.8, 1.0, (1.00, 0.67, 0.43, 0.18)),
        (0.6, 0.8, (1.25, 0.83, 0.54, 0.22)),
        (0.4, 0.6, (1.67, 1.11, 0.71, 0.29)),
        (0.0, 0.4, (2.50, 1.67, 1.07, 0.44)),
    ],
}

RHO_EDGES = (0.30, 0.40, 0.50, 0.60)
RHO_LABELS = ("ρc≤0.30", "0.30<ρc≤0.40", "0.40<ρc≤0.50", "0.50<ρc≤0.60")
FJ_TABLE = ((0.40, 0.20), (0.60, 0.15))

A_COEF = 11.384
A_EXP = -0.6241

# ---------------------------------------------------------------------------
# GB 50176-2016 附录 A 热工设计区属
#   _CITY_A01  表 A.0.1 全国主要城镇（354 条）      城镇|省份|二级区属代号
#   _CITY_A02  表 A.0.2 参考城镇（125 条）          目标城镇|省份|参考城镇
#   _CITY_SUPP 地级市/州/盟补充（195 条）           城市|省份|二级区属代号|参考城镇
# 表 A.0.1 / A.0.2 数据取自 GB 50176-2016 附录 A 录入本（维基文库），逐条核对过。
# 补充表用于表内未列的地级市：按参考城镇归到同省同区属的城镇，只作判区用。
# ---------------------------------------------------------------------------
_CITY_A01 = (
    "北京|北京|2B;天津|天津|2B;上海|上海|3A;重庆|重庆|3B;奉节|重庆|3A;梁平|重庆|3A;酉阳|重庆|3A;哈尔滨|黑龙江|1B;漠河|黑龙江|1A;"
    "呼玛|黑龙江|1A;黑河|黑龙江|1A;嫩江|黑龙江|1A;孙吴|黑龙江|1A;克山|黑龙江|1B;齐齐哈尔|黑龙江|1B;海伦|黑龙江|1B;伊春|黑龙江|1A;富锦|黑龙江|1B;"
    "泰来|黑龙江|1B;安达|黑龙江|1B;宝清|黑龙江|1B;通河|黑龙江|1B;尚志|黑龙江|1B;鸡西|黑龙江|1B;虎林|黑龙江|1B;牡丹江|黑龙江|1B;绥芬河|黑龙江|1B;"
    "长春|吉林|1C;前郭尔罗斯|吉林|1C;长岭|吉林|1C;四平|吉林|1C;敦化|吉林|1B;桦甸|吉林|1B;延吉|吉林|1C;临江|吉林|1C;集安|吉林|1C;"
    "长白|吉林|1B;沈阳|辽宁|1C;彰武|辽宁|1C;清原|辽宁|1C;朝阳|辽宁|2A;锦州|辽宁|2A;本溪|辽宁|1C;营口|辽宁|2A;宽甸|辽宁|1C;"
    "丹东|辽宁|2A;大连|辽宁|2A;呼和浩特|内蒙古|1C;图里河|内蒙古|1A;海拉尔|内蒙古|1A;新巴尔虎右旗|内蒙古|1A;博克图|内蒙古|1A;东乌珠穆沁旗|内蒙古|1B;额济纳旗|内蒙古|1C;"
    "拐子湖|内蒙古|1C;巴音毛道|内蒙古|1C;二连浩特|内蒙古|1B;那仁宝拉格|内蒙古|1A;满都拉|内蒙古|1C;阿巴嘎旗|内蒙古|1B;海力素|内蒙古|1C;朱日和|内蒙古|1C;乌拉特后旗|内蒙古|1C;"
    "达尔罕茂明安联合旗|内蒙古|1C;化德|内蒙古|1B;集宁|内蒙古|1C;吉兰泰|内蒙古|2A;临河|内蒙古|2A;鄂托克旗|内蒙古|1C;东胜|内蒙古|1C;西乌珠穆沁旗|内蒙古|1B;扎鲁特旗|内蒙古|1C;"
    "巴林左旗|内蒙古|1C;锡林浩特|内蒙古|1B;林西|内蒙古|1C;通辽|内蒙古|1C;多伦|内蒙古|1B;赤峰|内蒙古|1C;宝国图|内蒙古|1C;济南|山东|2B;德州|山东|2B;"
    "惠民县|山东|2B;长岛|山东|2A;龙口|山东|2A;成山头|山东|2A;莘县|山东|2A;沂源|山东|2A;潍坊|山东|2A;青岛|山东|2A;海阳|山东|2A;"
    "定陶|山东|2B;兖州|山东|2B;日照|山东|2A;石家庄|河北|2B;蔚县|河北|1C;邢台|河北|2B;丰宁|河北|1C;围场|河北|1C;张家口|河北|2A;"
    "怀来|河北|2A;承德|河北|2A;青龙|河北|2A;唐山|河北|2A;乐亭|河北|2A;保定|河北|2B;郑州|河南|2B;安阳|河南|2B;孟津|河南|2A;"
    "南阳|河南|3A;西华|河南|2B;驻马店|河南|3A;信阳|河南|3A;固始|河南|3A;太原|山西|2A;大同|山西|1C;河曲|山西|1C;原平|山西|2A;"
    "离石|山西|2A;榆社|山西|2A;介休|山西|2A;运城|山西|2B;阳城|山西|2A;西安|陕西|2B;榆林|陕西|2A;延安|陕西|2A;宝鸡|陕西|2A;"
    "汉中|陕西|3A;安康|陕西|3A;兰州|甘肃|2A;马鬃山|甘肃|1C;敦煌|甘肃|2A;玉门镇|甘肃|1C;酒泉|甘肃|1C;张掖|甘肃|1C;民勤|甘肃|2A;"
    "乌鞘岭|甘肃|1A;华家岭|甘肃|1C;平凉|甘肃|2A;西峰镇|甘肃|2A;合作|甘肃|1B;武都|甘肃|3A;天水|甘肃|2A;银川|宁夏|2A;中宁|宁夏|2A;"
    "盐池|宁夏|2A;西宁|青海|1C;茫崖|青海|1B;冷湖|青海|1B;大柴旦|青海|1B;德令哈|青海|1C;刚察|青海|1A;格尔木|青海|1C;都兰|青海|1B;"
    "五道梁|青海|1A;沱沱河|青海|1A;杂多|青海|1A;曲麻莱|青海|1A;玉树|青海|1B;玛多|青海|1A;达日|青海|1A;河南|青海|1A;乌鲁木齐|新疆|1C;"
    "哈巴河|新疆|1C;阿勒泰|新疆|1B;富蕴|新疆|1B;塔城|新疆|1C;和布克赛尔|新疆|1B;克拉玛依|新疆|1C;北塔山|新疆|1B;精河|新疆|1C;奇台|新疆|1C;"
    "伊宁|新疆|2A;巴仑台|新疆|1C;七角井|新疆|2B;巴音布鲁克|新疆|1A;吐鲁番|新疆|2B;库车|新疆|2A;库尔勒|新疆|2B;喀什|新疆|2A;阿合奇|新疆|1C;"
    "巴楚|新疆|2A;阿拉尔|新疆|2A;铁干里克|新疆|2B;若羌|新疆|2B;莎车|新疆|2A;皮山|新疆|2A;和田|新疆|2A;伊吾|新疆|1B;哈密|新疆|2B;"
    "拉萨|西藏|2A;狮泉河|西藏|1A;班戈|西藏|1A;那曲|西藏|1A;申扎|西藏|1A;日喀则|西藏|1C;定日|西藏|1B;隆子|西藏|1C;帕里|西藏|1A;"
    "索县|西藏|1B;丁青|西藏|1B;昌都|西藏|2A;林芝|西藏|2A;合肥|安徽|3A;亳州|安徽|2B;阜阳|安徽|3A;蚌埠|安徽|3A;霍山|安徽|3A;"
    "芜湖县|安徽|3A;安庆|安徽|3A;南京|江苏|3A;徐州|江苏|2B;赣榆|江苏|2A;射阳|江苏|2B;东台|江苏|3A;吕泗|江苏|3A;溧阳|江苏|3A;"
    "杭州|浙江|3A;嵊泗|浙江|3A;定海|浙江|3A;嵊州|浙江|3A;石浦|浙江|3A;衢州|浙江|3A;丽水|浙江|3B;临海|浙江|3A;大陈岛|浙江|3A;"
    "武汉|湖北|3A;房县|湖北|2A;老河口|湖北|3A;枣阳|湖北|3A;钟祥|湖北|3A;麻城|湖北|3A;恩施|湖北|3A;宜昌|湖北|3A;荆州|湖北|3A;"
    "长沙|湖南|3A;桑植|湖南|3A;岳阳|湖南|3A;沅陵|湖南|3A;常德|湖南|3A;芷江|湖南|3A;邵阳|湖南|3A;通道|湖南|3A;武冈|湖南|3A;"
    "零陵|湖南|3A;郴州|湖南|3A;南昌|江西|3A;修水|江西|3A;宜春|江西|3A;吉安|江西|3B;赣州|江西|3B;景德镇|江西|3A;南城|江西|3A;"
    "广昌|江西|3B;寻乌|江西|3B;成都|四川|3A;若尔盖|四川|1B;德格|四川|1C;甘孜|四川|1C;色达|四川|1A;道孚|四川|2A;马尔康|四川|2A;"
    "松潘|四川|1C;平武|四川|3A;绵阳|四川|3A;巴塘|四川|2A;理塘|四川|1B;雅安|四川|3A;稻城|四川|1C;康定|四川|1C;九龙|四川|2A;"
    "宜宾|四川|3B;西昌|四川|5A;会理|四川|5A;万源|四川|3A;阆中|四川|3A;达州|四川|3A;南充|四川|3A;泸州|四川|3B;贵阳|贵州|5A;"
    "威宁|贵州|2A;毕节|贵州|2A;遵义|贵州|3A;思南|贵州|3A;三穗|贵州|3A;兴义|贵州|5A;罗甸|贵州|3B;独山|贵州|5A;榕江|贵州|3B;"
    "昆明|云南|5A;德钦|云南|1C;昭通|云南|2A;丽江|云南|5A;会泽|云南|5A;腾冲|云南|5A;保山|云南|5A;大理|云南|5A;元谋|云南|4B;"
    "楚雄|云南|5A;沾益|云南|5A;瑞丽|云南|5B;泸西|云南|5A;耿马|云南|5B;临沧|云南|5B;澜沧|云南|5B;景洪|云南|4B;思茅|云南|5B;"
    "元江|云南|4B;勐腊|云南|4B;江城|云南|5B;蒙自|云南|5B;广南|云南|5A;福州|福建|4A;邵武|福建|3B;武夷山市|福建|3B;浦城|福建|3A;"
    "福鼎|福建|3B;南平|福建|3B;长汀|福建|3B;永安|福建|3B;漳平|福建|4A;平潭|福建|4A;厦门|福建|4B;广州|广东|4B;连州|广东|3B;"
    "韶关|广东|3B;佛冈|广东|4A;连平|广东|4A;梅县|广东|4B;高要|广东|4B;河源|广东|4B;汕头|广东|4B;信宜|广东|4B;深圳|广东|4B;"
    "汕尾|广东|4B;湛江|广东|4B;阳江|广东|4B;上川岛|广东|4B;南宁|广西|4B;桂林|广西|3B;河池|广西|4A;柳州|广西|4A;蒙山|广西|3B;"
    "那坡|广西|4A;百色|广西|4B;桂平|广西|4B;梧州|广西|4A;龙州|广西|4B;钦州|广西|4B;北海|广西|4B;海口|海南|4B;东方|海南|4B;"
    "儋州|海南|4B;琼海|海南|4B;三亚|海南|4B;"
)

_CITY_A02 = (
    "海林|黑龙江|牡丹江;穆棱|黑龙江|鸡西;宁安|黑龙江|牡丹江;大庆|黑龙江|安达;龙井|吉林|延吉;图们|吉林|延吉;白山|吉林|临江;北票|辽宁|朝阳;灯塔|辽宁|沈阳;"
    "东港|辽宁|丹东;抚顺|辽宁|沈阳;葫芦岛|辽宁|锦州;凌海|辽宁|锦州;大石桥|辽宁|营口;盖州|辽宁|营口;乐陵|山东|惠民县;章丘|山东|济南;蓬莱|山东|长岛;"
    "招远|山东|龙口;荣成|山东|成山头;聊城|山东|莘县;高城|山东|德州;昌邑|山东|潍坊;胶州|山东|青岛;莱阳|山东|海阳;即墨|山东|青岛;乳山|山东|海阳;"
    "济宁|山东|兖州;曲阜|山东|兖州;黄岛|山东|青岛;泰安|山东|济南;滨州|山东|惠民县;安丘|山东|潍坊;邹城|山东|兖州;新乐|河北|石家庄;藁城|河北|石家庄;"
    "沙河|河北|邢台;任丘|河北|保定;鹿泉|河北|石家庄;三门峡|河南|运城;荥阳|河南|郑州;新郑|河南|郑州;周口|河南|西华;忻州|山西|原平;孝义|山西|介休;"
    "汾阳|山西|介休;晋城|山西|阳城;晋中|山西|太原;兴平|陕西|西安;咸阳|陕西|西安;嘉峪关|甘肃|酒泉;灵武|宁夏|银川;中卫|宁夏|中宁;阿图什|新疆|喀什;"
    "图木舒克|新疆|巴楚;淮北|安徽|徐州;淮南|安徽|蚌埠;马鞍山|安徽|南京;宣城|安徽|芜湖县;池州|安徽|安庆;连云港|江苏|赣榆;盐城|江苏|射阳;大丰|江苏|东台;"
    "仪征|江苏|南京;兴化|江苏|东台;启东|江苏|吕泗;金坛|江苏|溧阳;句容|江苏|南京;宜兴|江苏|溧阳;海门|江苏|吕泗;太仓|江苏|上海;通州|江苏|吕泗;"
    "姜堰|江苏|东台;临安|浙江|杭州;富阳|浙江|杭州;绍兴|浙江|杭州;上虞|浙江|嵊州;江山|浙江|衢州;台州|浙江|临海;丹江口|湖北|老河口;荆门|湖北|钟祥;"
    "当阳|湖北|宜昌;枝江|湖北|荆州;松滋|湖北|荆州;孝感|湖北|武汉;汉川|湖北|武汉;宜都|湖北|宜昌;怀化|湖南|芷江;韶山|湖南|长沙;湘潭|湖南|长沙;"
    "资兴|湖南|郴州;永州|湖南|零陵;临湘|湖南|岳阳;南康|江西|赣州;丰城|江西|南昌;乐平|江西|景德镇;江油|四川|绵阳;德阳|四川|绵阳;广汉|四川|成都;"
    "彭州|四川|成都;崇州|四川|成都;赤水|贵州|泸州;仁怀|贵州|遵义;清镇|贵州|贵阳;安宁|云南|昆明;普洱|云南|思茅;建阳|福建|武夷山市;三明|福建|永安;"
    "长乐|福建|福州;福清|福建|福州;英德|广东|佛冈;兴宁|广东|梅县;四会|广东|高要;从化|广东|佛冈;东莞|广东|广州;潮州|广东|汕头;揭阳|广东|汕头;"
    "阳春|广东|阳江;云浮|广东|高要;陆丰|广东|汕尾;高州|广东|信宜;佛山|广东|广州;雷州|广东|湛江;防城港|广西|钦州;万宁|海南|琼海;"
)

_CITY_SUPP = (
    "阿里|西藏|1A|狮泉河;山南|西藏|2A|拉萨;海北藏族|青海|1A|刚察;果洛藏族|青海|1A|达日;玉树藏族|青海|1B|玉树;海西蒙古族藏族|青海|1C|德令哈;海南藏族|青海|1C|西宁;"
    "黄南藏族|青海|1C|西宁;海东|青海|1C|西宁;石嘴山|宁夏|2A|银川;固原|宁夏|2A|银川;呼伦贝尔|内蒙古|1A|海拉尔;乌兰察布|内蒙古|1C|集宁;吴忠|宁夏|2A|银川;"
    "阿拉善|内蒙古|2A|银川;鄂尔多斯|内蒙古|1C|东胜;包头|内蒙古|1C|东胜;巴彦淖尔|内蒙古|2A|临河;克孜勒苏柯尔克孜|新疆|2B|七角井;乌海|内蒙古|2A|吉兰泰;兴安|内蒙古|1B|泰来;"
    "甘南藏族|甘肃|1B|合作;锡林郭勒|内蒙古|1B|锡林浩特;阿克苏|新疆|2A|阿拉尔;北屯|新疆|1B|阿勒泰;金昌|甘肃|2A|民勤;迪庆藏族|云南|1C|德钦;武威|甘肃|2A|民勤;"
    "临夏回族|甘肃|1C|西宁;博尔塔拉蒙古|新疆|1C|精河;胡杨河|新疆|1C|克拉玛依;白银|甘肃|2A|兰州;定西|甘肃|2A|兰州;双河|新疆|1C|精河;昌吉回族|新疆|1C|乌鲁木齐;"
    "五家渠|新疆|1C|乌鲁木齐;可克达拉|新疆|2A|伊宁;朔州|山西|1C|大同;伊犁哈萨克|新疆|2A|伊宁;庆阳|甘肃|2A|西峰镇;铁门关|新疆|2B|库尔勒;石河子|新疆|1C|克拉玛依;"
    "巴音郭楞蒙古|新疆|2B|库尔勒;昆玉|新疆|2A|和田;秦皇岛|河北|2A|乐亭;大兴安岭|黑龙江|1A|嫩江;廊坊|河北|2B|天津;阳泉|山西|2A|介休;大理白族|云南|5A|大理;"
    "吕梁|山西|2A|离石;曲靖|云南|5A|沾益;沧州|河北|2B|天津;衡水|河北|2B|德州;长治|山西|2A|榆社;临汾|山西|2B|运城;楚雄彝族|云南|5A|楚雄;"
    "白城|吉林|1B|泰来;邯郸|河北|2B|邢台;铁岭|辽宁|1C|沈阳;阜新|辽宁|1C|宝国图;松原|吉林|1C|前郭尔罗斯;东营|山东|2B|济南;陇南|甘肃|3A|武都;"
    "烟台|山东|2A|海阳;威海|山东|2A|成山头;玉溪|云南|5A|泸西;鹤岗|黑龙江|1B|宝清;淄博|山东|2B|惠民县;辽阳|辽宁|1C|沈阳;吉林|吉林|1B|敦化;"
    "佳木斯|黑龙江|1B|宝清;鞍山|辽宁|1C|沈阳;盘锦|辽宁|1C|沈阳;延边朝鲜族|吉林|1C|延吉;双鸭山|黑龙江|1B|宝清;绥化|黑龙江|1B|海伦;辽源|吉林|1C|清原;"
    "临沂|山东|2A|赣榆;七台河|黑龙江|1B|鸡西;枣庄|山东|2B|徐州;菏泽|山东|2B|定陶;通化|吉林|1C|临江;文山壮族苗族|云南|5B|蒙自;红河哈尼族彝族|云南|5B|蒙自;"
    "怒江傈僳族|云南|4B|元谋;德宏傣族景颇族|云南|5B|瑞丽;鹤壁|河南|2B|安阳;濮阳|河南|2B|安阳;新乡|河南|2B|郑州;焦作|河南|2B|郑州;济源|河南|2A|孟津;"
    "西双版纳傣族|云南|4B|景洪;开封|河南|2B|郑州;铜川|陕西|2A|榆林;洛阳|河南|2A|孟津;商丘|河南|2B|亳州;渭南|陕西|2B|西安;许昌|河南|2B|西华;"
    "平顶山|河南|3A|南阳;漯河|河南|2B|西华;商洛|陕西|2A|榆林;宿迁|江苏|2B|徐州;淮安|江苏|2B|射阳;扬州|江苏|3A|南京;泰州|江苏|3A|东台;"
    "南通|江苏|3A|吕泗;镇江|江苏|3A|南京;无锡|江苏|3A|溧阳;常州|江苏|3A|溧阳;苏州|江苏|3A|上海;宿州|安徽|2B|徐州;滁州|安徽|3A|南京;"
    "临高县|海南|4B|海口;文昌|海南|4B|琼海;定安县|海南|4B|琼海;澄迈县|海南|4B|海口;屯昌县|海南|4B|琼海;白沙黎族自治县|海南|4B|儋州;昌江黎族自治县|海南|4B|儋州;"
    "琼中黎族苗族自治县|海南|4B|儋州;六安|安徽|3A|霍山;五指山|海南|4B|儋州;乐东黎族自治县|海南|4B|儋州;陵水黎族自治县|海南|4B|三亚;保亭黎族苗族自治县|海南|4B|三亚;芜湖|安徽|3A|芜湖县;"
    "铜陵|安徽|3A|芜湖县;黄山|安徽|3A|衢州;十堰|湖北|2A|房县;嘉兴|浙江|3A|上海;湖州|浙江|3A|杭州;宁德|福建|3B|邵武;襄阳|湖北|3A|老河口;"
    "随州|湖北|3A|信阳;梅州|广东|4B|梅县;清远|广东|4B|广州;舟山|浙江|3A|定海;神农架林区|湖北|2A|房县;肇庆|广东|4B|高要;宁波|浙江|3A|定海;"
    "黄冈|湖北|3A|武汉;天门|湖北|3A|钟祥;惠州|广东|4B|深圳;金华|浙江|3B|丽水;莆田|福建|4A|平潭;泉州|福建|4B|厦门;龙岩|福建|4A|漳平;"
    "鄂州|湖北|3A|武汉;仙桃|湖北|3A|武汉;潜江|湖北|3A|荆州;中山|广东|4B|深圳;黄石|湖北|3A|武汉;珠海|广东|4B|深圳;江门|广东|4B|广州;"
    "漳州|福建|4B|厦门;咸宁|湖北|3A|武汉;茂名|广东|4B|湛江;温州|浙江|3B|福鼎;九江|江西|3A|南昌;上饶|江西|3A|衢州;甘孜藏族|四川|1C|康定;"
    "新余|江西|3A|宜春;鹰潭|江西|3B|广昌;萍乡|江西|3A|宜春;抚州|江西|3A|南城;阿坝藏族羌族|四川|2A|马尔康;恩施土家族苗族|湖北|3A|恩施;贺州|广西|3B|连州;"
    "来宾|广西|4A|柳州;贵港|广西|4B|桂平;崇左|广西|4B|龙州;玉林|广西|4B|信宜;张家界|湖南|3A|桑植;益阳|湖南|3A|长沙;娄底|湖南|3A|邵阳;"
    "株洲|湖南|3A|长沙;衡阳|湖南|3A|长沙;湘西土家族苗族|湖南|3A|沅陵;凉山彝族|四川|5A|西昌;六盘水|贵州|2A|毕节;攀枝花|四川|4B|元谋;安顺|贵州|5A|兴义;"
    "黔西南布依族苗族|贵州|5A|兴义;铜仁|贵州|3A|芷江;广元|四川|3A|汉中;黔东南苗族侗族|贵州|3A|三穗;巴中|四川|3A|阆中;黔南布依族苗族|贵州|5A|独山;遂宁|四川|3A|南充;"
    "广安|四川|3A|南充;资阳|四川|3A|成都;内江|四川|3B|泸州;眉山|四川|3A|成都;自贡|四川|3B|宜宾;乐山|四川|3B|宜宾;"
)

# 二级区属代号 -> (一级区名, 查表气候区)
# 查表气候区只对夏热冬冷 / 夏热冬暖有值；严寒、寒冷、温和不在 JGJ/T 359 查表范围。
# 二级区属代号 -> (一级区名, 查表气候区或 None)
# 查表气候区只对夏热冬冷 / 夏热冬暖有值；严寒、寒冷、温和不在 JGJ/T 359 查表范围。
# 4A / 4B 与 JGJ/T 359 的「夏热冬暖(北区) / (南区)」对应（北区 HDD18 500~700，南区 <500）。
ZONE_CODES = {
    "1A": ("严寒", None),
    "1B": ("严寒", None),
    "1C": ("严寒", None),
    "2A": ("寒冷", None),
    "2B": ("寒冷", None),
    "3A": ("夏热冬冷", "夏热冬冷"),
    "3B": ("夏热冬冷", "夏热冬冷"),
    "4A": ("夏热冬暖", "夏热冬暖(北区)"),
    "4B": ("夏热冬暖", "夏热冬暖(南区)"),
    "5A": ("温和", None),
    "5B": ("温和", None),
}

PROVINCES = (
    "北京", "天津", "上海", "重庆", "河北", "山西", "辽宁", "吉林", "黑龙江", "江苏",
    "浙江", "安徽", "福建", "江西", "山东", "河南", "湖北", "湖南", "广东", "海南",
    "四川", "贵州", "云南", "陕西", "甘肃", "青海", "台湾", "内蒙古", "广西", "西藏",
    "宁夏", "新疆", "香港", "澳门",
)

_CITY_SUFFIXES = ("市", "地区", "自治州", "盟", "林区", "县")


def _split_rows(chunk) -> list:
    return [x for x in "".join(chunk).split(";") if x]


def _city_key(name: str) -> str:
    """把「福州市」「克孜勒苏柯尔克孜自治州」这类写法归一成表里的短名。"""
    t = "".join(str(name).split())
    for suf in _CITY_SUFFIXES:
        if t.endswith(suf) and len(t) > len(suf):
            return t[: -len(suf)]
    return t


def _build_city_index() -> dict:
    idx: dict = {}
    for row in _split_rows(_CITY_A01):
        name, prov, code = row.split("|")
        idx[name] = {"name": name, "province": prov, "code": code, "basis": "A01", "ref": None}
    refs = {}
    for row in _split_rows(_CITY_A02):
        name, prov, ref = row.split("|")
        refs[name] = (prov, ref)
    for name, (prov, ref) in refs.items():
        hit = idx.get(ref)
        if hit is not None:
            idx[name] = {"name": name, "province": prov, "code": hit["code"], "basis": "A02", "ref": ref}
    for row in _split_rows(_CITY_SUPP):
        name, prov, code, ref = row.split("|")
        if name in idx:
            continue
        idx[name] = {"name": name, "province": prov, "code": code, "basis": "SUPP", "ref": ref}
    return idx


CITY_INDEX = _build_city_index()
_CITY_KEYS = {_city_key(k): k for k in CITY_INDEX}


def city_label(info) -> str:
    """城市显示名：直辖市/省名与市名相同就不重复写，如「北京」「湖州（浙江）」。"""
    if not info:
        return ""
    if info.get("province") and info["province"] != info.get("city"):
        return f"{info['city']}（{info['province']}）"
    return str(info.get("city") or "")


def resolve_city(raw):
    """按 GB 50176-2016 附录 A 判城市热工设计区属。认不出返回 None。"""
    text = "".join(str(raw or "").split())
    if not text:
        return None
    text = text.replace("（", "(").replace("）", ")")
    cands = [text]
    for prov in PROVINCES:
        if text.startswith(prov) and len(text) > len(prov):
            rest = text[len(prov):]
            cands.append(rest.lstrip("省市自治区壮族回族维吾尔"))
            cands.append(rest)
            break
    for c in list(cands):
        key = _city_key(c)
        if key and key != c:
            cands.append(key)
    for c in cands:
        if not c:
            continue
        hit = CITY_INDEX.get(c) or CITY_INDEX.get(_CITY_KEYS.get(c, ""))
        if hit is not None:
            code = hit["code"]
            level1, lookup_zone = ZONE_CODES.get(code, (None, None))
            out = {
                "query": str(raw).strip(),
                "city": hit["name"],
                "province": hit["province"],
                "code": code,
                "zone_name": f"{level1}{code[1]}区" if level1 else code,
                "level1": level1,
                "lookup_zone": lookup_zone,
                "basis": hit["basis"],
                "ref": hit["ref"],
            }
            out["basis_text"] = {
                "A01": "GB 50176-2016 附录 A 表 A.0.1 直接列出",
                "A02": f"GB 50176-2016 附录 A 表 A.0.2 参考城镇「{hit['ref']}」",
                "SUPP": f"按参考城镇「{hit['ref']}」归入同省同区属（表 A.0.1 未列该市，作判区参考）",
            }[hit["basis"]]
            return out
    return None

# 与网页计算器同源的材料库（只保留计算用到的 lambda、alpha）
MATERIALS = {
    "钢筋混凝土": (1.740, 1.00),
    "碎石/细石混凝土": (1.510, 1.00),
    "烧结多孔砖、烧结空心砖": (0.580, 1.00),
    "烧结普通砖砌体": (0.810, 1.00),
    "蒸压加气混凝土砌块 B06": (0.190, 1.25),
    "蒸压加气混凝土砌块 B07": (0.220, 1.25),
    "水泥砂浆": (0.930, 1.00),
    "石灰水泥砂浆": (0.870, 1.00),
    "聚合物抗裂砂浆": (0.930, 1.00),
    "聚合物水泥防水浆料": (0.930, 1.00),
    "干混砂浆": (0.930, 1.00),
    "耐碱玻纤网格布": (0.070, 1.00),
    "保温抹灰石膏砂浆": (0.078, 1.25),
    "无机保温砂浆 II 型": (0.072, 1.25),
    "无机轻集料保温砂浆 I 型": (0.070, 1.25),
    "膨胀玻化微珠保温砂浆": (0.070, 1.25),
    "无机轻集料保温板 I 型": (0.060, 1.20),
    "挤塑聚苯板 XPS": (0.030, 1.10),
    "模塑聚苯板 EPS": (0.039, 1.10),
    "岩棉板": (0.040, 1.20),
    "聚氨酯硬泡": (0.024, 1.10),
    "石材/花岗岩": (3.490, 1.00),
}


class CalcError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _norm(text: str) -> str:
    return "".join(ch for ch in str(text) if not ch.isspace() and ch not in "-_/\\·、,，")


def resolve_material(name: str):
    if name in MATERIALS:
        return MATERIALS[name]
    key = _norm(name)
    hits = [k for k in MATERIALS if _norm(k) == key]
    if not hits:
        hits = [k for k in MATERIALS if key and (key in _norm(k) or _norm(k) in key)]
    if len(hits) == 1:
        return MATERIALS[hits[0]]
    return None


def resolve_standard(raw: str) -> str:
    text = str(raw or "").strip()
    up = text.upper().replace(" ", "")
    if not up:
        raise CalcError("standard_missing", "缺少计算标准")
    if "JGJ" in up or "359" in up or text in ("行标", "行业标准"):
        return STD_JGJ
    if "DBJ" in up or "13-62" in up or "福建" in text:
        return STD_FJ
    raise CalcError(
        "standard_unsupported",
        "本技能未内置该标准。可用标准：" + "；".join(STANDARDS),
    )


def resolve_zone(raw: str):
    text = str(raw or "").strip()
    if not text:
        return None
    if text in ZONE_ALIASES:
        return ZONE_ALIASES[text]
    clean = text.replace("地区", "").replace("（", "(").replace("）", ")")
    if clean in ZONE_ALIASES:
        return ZONE_ALIASES[clean]
    return None


def num(value, field: str, *, lo=None, hi=None):
    if value is None or value == "":
        raise CalcError("missing_field", f"缺少输入：{field}")
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise CalcError("invalid_field", f"{field} 必须是数字，收到 {value!r}")
    if not math.isfinite(v):
        raise CalcError("invalid_field", f"{field} 必须是有限数字")
    if lo is not None and v < lo - 1e-12:
        raise CalcError("invalid_field", f"{field} 不能小于 {lo}，收到 {v}")
    if hi is not None and v > hi + 1e-12:
        raise CalcError("invalid_field", f"{field} 不能大于 {hi}，收到 {v}")
    return v


def a_coef(rho: float, standard: str) -> tuple[float, bool]:
    """返回 (a, capped)。福建 ρ≥0.5 时 a 取 1.0；行标按拟合式不设上限。"""
    if standard == STD_FJ and rho >= 0.5 - 1e-12:
        return 1.0, True
    if rho <= 0:
        return 1.0, False
    return A_COEF * (rho * 100) ** A_EXP, False


def pick_rho_idx(rho: float):
    for i, edge in enumerate(RHO_EDGES):
        if rho <= edge + 1e-12:
            return i
    return -1


def lookup_jgj(zone: str, k: float, rho: float, element: str):
    idx = pick_rho_idx(rho)
    out = {"req": None, "k_band": "", "rho_band": "", "why": ""}
    if idx < 0:
        out["rho_band"] = "ρc>0.60（超表）"
        out["why"] = "ρc 超过 0.60，表格未覆盖；请核对 TSR 与污染变化率"
        return out
    out["rho_band"] = RHO_LABELS[idx]
    rows = (TABLE_C01 if element == "外墙" else TABLE_C02)[zone]
    for lo, hi, vals in rows:
        if (lo == 0.0 and k <= hi + 1e-12) or (lo < k <= hi + 1e-12):
            out["k_band"] = f"K≤{hi:g}" if lo == 0.0 else f"{lo:g}<K≤{hi:g}"
            out["req"] = vals[idx]
            return out
    max_k = rows[0][1]
    out["k_band"] = f"K={k:.2f} 超表"
    if k > max_k:
        out["why"] = (
            f"K={k:.2f} 超出该气候区表格上限（K≤{max_k:g}）；"
            + (
                "夏热冬冷地区只覆盖 K≤1.5，若原设计有保温层请核对是否漏算构造层，否则该标准不适用"
                if zone == "夏热冬冷"
                else "请核对墙体构造是否漏算，或改用其他标准"
            )
        )
    else:
        out["why"] = f"K={k:.2f} 低于表格下限"
    return out


def lookup_fj(rho: float):
    out = {"req": None, "rho_band": "", "k_band": "—（不分 K 档）", "why": ""}
    for edge, val in FJ_TABLE:
        if rho <= edge + 1e-12:
            out["rho_band"] = f"ρ′≤{edge:.2f}"
            out["req"] = val
            return out
    out["rho_band"] = "ρ′>0.60（超表）"
    out["why"] = "ρ′ 超过 0.60，表 4.1.14 未覆盖；请核对 TSR 与污染变化率"
    return out


def fx(value, digits=3) -> str:
    if value is None or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "—"
    return f"{value:.{digits}f}"


def calculate(payload: dict) -> dict:
    project = str(payload.get("project") or "项目").strip() or "项目"
    precalc = str(payload.get("mode") or "full").strip().lower() in ("precalc", "pre", "中间量", "仅中间量")
    std = resolve_standard(payload.get("standard") or (STD_JGJ if precalc else None))

    warnings: list[dict] = []

    # 涂层
    coating = payload.get("coating") or {}
    mode = str(coating.get("mode") or "single").strip().lower()
    if mode in ("复合", "composite", "mid", "双涂层", "中涂+面漆"):
        mode = "composite"
    elif mode in ("单层", "single", "face"):
        mode = "single"
    else:
        raise CalcError("invalid_field", "coating.mode 只能是 single 或 composite")

    tsr_face = num(coating.get("tsr_face"), "coating.tsr_face", lo=0, hi=1)
    if mode == "composite":
        tsr_mid = num(coating.get("tsr_mid"), "coating.tsr_mid", lo=0, hi=1)
        tau = 0.5 if coating.get("tau") in (None, "") else num(coating.get("tau"), "coating.tau", lo=0, hi=1)
        tsr_total = tsr_face + (1 - tsr_face) * tau * tsr_mid
        warnings.append({
            "code": "composite_estimate",
            "message": "中涂+面漆按两块独立样板合成估算，τ 取经验值；有复合样板实测值时应直接用实测 TSR 的 single 模式",
        })
    else:
        tsr_mid = None
        tau = None
        tsr_total = tsr_face

    tsr_total = min(1.0, max(0.0, tsr_total))

    # 污染修正
    pollution = payload.get("pollution") or {}
    source = str(pollution.get("source") or "").strip().lower()
    if source in ("变化率", "rate", "变化率%", "降幅"):
        source = "rate"
    elif source in ("tsr", "实测", "污染后tsr", "污染后 TSR 实测"):
        source = "tsr"
    elif source in ("est", "估算", "规范估算", "按规范估算"):
        source = "est"
    else:
        raise CalcError("missing_field", "pollution.source 需为 rate（污染后变化率）、tsr（污染后 TSR 实测）或 est（按规范估算）")

    a_val = None
    capped = False
    rho_before = None
    rho_c = None
    if source == "tsr":
        tsr_poll = num(pollution.get("tsr_polluted"), "pollution.tsr_polluted", lo=0, hi=1)
        rho_c = 1.0 - tsr_poll
    elif source == "rate":
        rate = num(pollution.get("rate_percent"), "pollution.rate_percent", lo=0, hi=100)
        tsr_poll = min(1.0, max(0.0, tsr_total * (1 - rate / 100.0)))
        rho_c = 1.0 - tsr_poll
    else:
        rho_before = 1.0 - tsr_total
        a_val, capped = a_coef(rho_before, std)
        rho_c = min(1.0, max(0.0, rho_before * a_val))
        tsr_poll = 1.0 - rho_c

    rho_before = 1.0 - tsr_total if rho_before is None else rho_before
    if rho_before >= 0.5 - 1e-9:
        warnings.append({
            "code": "dark_coating_standard_diff",
            "message": (
                f"污染前吸收系数 ρ={rho_before:.3f}（≥0.5，深色涂料）。"
                f"行标按拟合式折减，福建 H.0.1 规定 ρ≥0.5 时 a 取 1.0；换标准结果可能不同，报审前与设计院确认口径"
            ),
        })

    # 气候区：优先用显式 zone；没给就看 city，按 GB 50176-2016 附录 A 判
    zone_in = payload.get("zone")
    city_in = payload.get("city") or payload.get("location")
    zone = resolve_zone(zone_in)
    zone_source = "zone" if zone is not None else None
    city_info = None
    has_city = bool(str(city_in or "").strip())
    if zone is None and has_city:
        city_info = resolve_city(city_in)
        if city_info is not None:
            zone = city_info["lookup_zone"]
            zone_source = "city"
            if zone is None and not precalc and STANDARDS[std]["needs_zone"]:
                raise CalcError(
                    "zone_unsupported",
                    f"按 GB 50176-2016 附录 A，{city_label(city_info)} 属"
                    f"{city_info['zone_name']}（{city_info['code']}，{city_info['level1']}地区）；"
                    f"JGJ/T 359-2015 只覆盖夏热冬冷、夏热冬暖（北区、南区），该气候区不在查表范围，不能硬算。",
                )
    elif zone is not None and has_city:
        # 显式 zone 优先，城市只作记录；两者对不上时提醒，不擅自改
        city_info = resolve_city(city_in)
        if city_info is not None and STANDARDS[std]["needs_zone"]:
            if city_info["lookup_zone"] is None:
                warnings.append({
                    "code": "zone_city_mismatch",
                    "message": (
                        f"给定气候区「{zone}」，但按 GB 50176-2016 附录 A，"
                        f"{city_label(city_info)} 属 {city_info['zone_name']}"
                        f"（{city_info['code']}），不在 JGJ/T 359-2015 查表范围；已按给定 zone 计算，请确认城市"
                    ),
                })
            elif city_info["lookup_zone"] != zone:
                warnings.append({
                    "code": "zone_city_mismatch",
                    "message": (
                        f"给定气候区「{zone}」与 GB 50176-2016 附录 A 中 {city_label(city_info)}"
                        f" 的 {city_info['zone_name']}（{city_info['code']}）"
                        f"（对应查表气候区「{city_info['lookup_zone']}」）不一致；已按给定 zone 计算，请确认"
                    ),
                })
    if not precalc and STANDARDS[std]["needs_zone"] and zone is None:
        if city_info is None and str(city_in or "").strip():
            raise CalcError(
                "zone_unsupported",
                f"未能在 GB 50176-2016 附录 A 中识别城市「{city_in}」。请直接给气候区"
                f"（夏热冬冷 / 夏热冬暖(北区) / 夏热冬暖(南区)），或换成省会等大城市名再试。",
            )
        raise CalcError(
            "zone_unsupported",
            "缺少或无法识别气候区。JGJ/T 359-2015 只覆盖：夏热冬冷、夏热冬暖(北区)、夏热冬暖(南区)；"
            "严寒、寒冷地区不在查表范围内。可以给 zone，也可以给 city 让脚本按 GB 50176-2016 附录 A 判区。",
        )

    element_in = str(payload.get("element") or "外墙").strip() or "外墙"
    if std == STD_FJ:
        if element_in not in ("外墙", "屋面"):
            raise CalcError("invalid_field", "element 只能是 外墙 或 屋面")
        if element_in != "外墙":
            warnings.append({
                "code": "fj_wall_only",
                "message": "福建地标表 4.1.14 对屋面与外墙同值，但本工具按业务口径只算外墙，已按外墙处理",
            })
        element = "外墙"
    else:
        if element_in not in ("外墙", "屋面"):
            raise CalcError("invalid_field", "element 只能是 外墙 或 屋面")
        element = element_in

    # 墙体构造
    layers_out: list[dict] = []
    sum_r = None
    k_val = None
    if std == STD_JGJ:
        raw_layers = payload.get("layers")
        if not raw_layers:
            raw_layers = []
        if not isinstance(raw_layers, list) or (not raw_layers and not precalc):
            raise CalcError("layers_required", "JGJ/T 359-2015 需要墙体构造层（不含涂料层）")
        sum_r = 0.0
        for i, item in enumerate(raw_layers, 1):
            if not isinstance(item, dict):
                raise CalcError("invalid_field", f"第 {i} 层构造格式不对")
            name = str(item.get("name") or f"构造层{i}")
            raw_thick = item.get("thickness_mm")
            # 热阻：用户可能给 r / R / thermal_resistance（单位 m²·K/W）
            raw_r = None
            for key in ("r", "R", "thermal_resistance", "resistance"):
                if item.get(key) not in (None, ""):
                    raw_r = item.get(key)
                    break
            lam = item.get("lambda")
            alpha = item.get("alpha")
            has_thick = raw_thick not in (None, "")
            # 缺厚度但有热阻：需要 λ、α 才能反推，先去材料库补 λ/α
            if not has_thick and raw_r is None:
                raise CalcError(
                    "missing_field",
                    f"第 {i} 层缺少 thickness_mm；也可以改给热阻 r（m²·K/W），脚本按材料 λ、α 反推厚度",
                )
            if lam in (None, "") or alpha in (None, ""):
                mat = resolve_material(name)
                if mat is None:
                    raise CalcError(
                        "material_unknown",
                        f"材料「{name}」不在内置库，请补充 lambda 与 alpha",
                    )
                lam = mat[0] if lam in (None, "") else lam
                alpha = mat[1] if alpha in (None, "") else alpha
            lam = num(lam, f"第 {i} 层 lambda", lo=0)
            alpha = num(alpha, f"第 {i} 层 alpha", lo=0)
            derived: list[str] = []
            if has_thick:
                thick = num(raw_thick, f"第 {i} 层 thickness_mm", lo=0, hi=2000)
                r = thick / 1000.0 / (lam * alpha) if lam > 0 and alpha > 0 else 0.0
            else:
                r_in = num(raw_r, f"第 {i} 层 r", lo=0)
                if lam <= 0 or alpha <= 0:
                    raise CalcError(
                        "invalid_field",
                        f"第 {i} 层给了热阻 r={r_in}，但 lambda / alpha 不完整（需 >0）才能反推厚度",
                    )
                thick = r_in * lam * alpha * 1000.0
                if thick > 2000 + 1e-6:
                    raise CalcError(
                        "invalid_field",
                        f"第 {i} 层由 r={r_in} 反推厚度得 {thick:.1f} mm，超过 2000 mm 上限，请核对 r 的单位（应为 m²·K/W）",
                    )
                thick = round(thick, 3)
                r = thick / 1000.0 / (lam * alpha)
                derived.append("thickness_mm")
                warnings.append({
                    "code": "layer_derived",
                    "message": (
                        f"第 {i} 层「{name}」未给厚度，按 r={r_in:g} (m²·K/W)、λ={lam:g}、α={alpha:g} "
                        f"反推厚度 δ={thick:g} mm（δ = r·λ·α·1000）；厚度为反推值，请核对"
                    ),
                })
            sum_r += r
            layers_out.append({
                "name": name, "thickness_mm": thick,
                "lambda": lam, "alpha": alpha, "r": round(r, 6),
                "derived": derived,
            })
        if not raw_layers:
            sum_r = None
        else:
            r0 = sum_r + R_SURF
            k_val = 1.0 / r0 if r0 > 0 else None
            if k_val is None:
                raise CalcError("invalid_field", "墙体总热阻为 0，请检查构造层")
    else:
        layers_out = []

    # 查表
    if precalc:
        q = {"req": None, "k_band": "", "rho_band": "", "why": ""}
    elif std == STD_JGJ:
        q = lookup_jgj(zone, k_val, rho_c, element)
    else:
        q = lookup_fj(rho_c)

    req = q["req"]
    k_prime = None
    sum_r_with_req = None
    if req is not None:
        if std == STD_JGJ and k_val is not None:
            sum_r_with_req = sum_r + req
            k_prime = 1.0 / ((sum_r + R_SURF) + req)
    if req is None and not precalc:
        warnings.append({"code": "out_of_table", "message": q["why"] or q["rho_band"]})

    if source == "est":
        warnings.append({"code": "estimate_used", "message": "ρc 由规范估算公式推得，非实测值，计算书需注明估算"})

    # 设计要求
    design = payload.get("design") or {}
    d_req = None if design.get("req") in (None, "") else num(design.get("req"), "design.req", lo=0)
    d_k = None if design.get("k_limit") in (None, "") else num(design.get("k_limit"), "design.k_limit", lo=0)

    # 保温层（折算厚度）
    ins = payload.get("insulation") or {}
    ins_name = str(ins.get("name") or "").strip()
    ins_lam = ins.get("lambda")
    ins_alpha = ins.get("alpha")
    if ins_name and (ins_lam in (None, "") or ins_alpha in (None, "")):
        mat = resolve_material(ins_name)
        if mat is None:
            raise CalcError("material_unknown", f"保温材料「{ins_name}」不在内置库，请补充 lambda 与 alpha")
        ins_lam = mat[0] if ins_lam in (None, "") else ins_lam
        ins_alpha = mat[1] if ins_alpha in (None, "") else ins_alpha
    ins_lam = None if ins_lam in (None, "") else num(ins_lam, "insulation.lambda", lo=0)
    ins_alpha = None if ins_alpha in (None, "") else num(ins_alpha, "insulation.alpha", lo=0)
    ins_ready = bool(ins_lam and ins_alpha)

    equiv_mm = None
    need_mm = None
    gap = None
    if req is not None and ins_ready:
        equiv_mm = req * ins_lam * ins_alpha * 1000.0

    # 结论
    verdict_code = "no_design_target"
    verdict = ""
    if precalc:
        verdict_code = "precalc"
        verdict = "仅计算污染修正与中间量，未查表"
    elif req is None:
        verdict_code = "out_of_table"
        verdict = f"无法查表：{q['why'] or q['rho_band']}"
    elif d_req is not None and d_req > 0:
        gap = d_req - req
        if gap <= 1e-9:
            verdict_code = "fully_replace"
            verdict = f"等效热阻 {fx(req, 2)} ≥ 原设计热阻 {fx(d_req, 3)}，本涂料可完全替代原设计保温层"
            if ins_ready:
                verdict += f"（相当于 {fx(equiv_mm, 1)} mm {ins_name or '保温层'} 的热阻）"
        else:
            verdict_code = "partial"
            if ins_ready:
                need_mm = gap * ins_lam * ins_alpha * 1000.0
                verdict = (
                    f"等效热阻 {fx(req, 2)} < 原设计热阻 {fx(d_req, 3)}，缺口 {fx(gap, 3)}；"
                    f"需再配约 {fx(need_mm, 1)} mm {ins_name or '保温层'}"
                )
            else:
                verdict = f"等效热阻 {fx(req, 2)} < 原设计热阻 {fx(d_req, 3)}，缺口 {fx(gap, 3)}，未能完全替代"
    elif std == STD_JGJ and d_k is not None and d_k > 0 and k_prime is not None:
        if k_prime <= d_k + 1e-9:
            verdict_code = "k_ok"
            verdict = f"折算后 K′ = {fx(k_prime, 2)} ≤ 设计限值 {fx(d_k, 2)}，满足"
        else:
            verdict_code = "k_fail"
            verdict = f"折算后 K′ = {fx(k_prime, 2)} > 设计限值 {fx(d_k, 2)}，不满足"
    elif std == STD_FJ and d_k is not None and d_k > 0:
        verdict_code = "fj_no_k"
        verdict = "福建地标给出当量附加热阻，不做 K′ 折算；请改填原设计热阻 R 来判断替代性"
    else:
        if std == STD_FJ:
            verdict = f"当量附加热阻已算出（{fx(req, 2) if req is not None else '超表'} m²·K/W），直接计入墙体总热阻"
        else:
            verdict = f"等效热阻已算出（{fx(req, 2) if req is not None else '超表'} m²·K/W）；填原设计热阻或 K 限值可判定替代性"

    # 步骤文本
    steps: list[str] = []
    n = 0
    if std == STD_JGJ and sum_r is not None:
        n += 1
        steps.append(
            f"墙体总热阻 R₀ = Ri + ΣR + Re = 0.11 + {fx(sum_r, 4)} + 0.04 = {fx(sum_r + R_SURF, 3)} m²·K/W；"
            f"无涂料传热系数 K = 1/{fx(sum_r + R_SURF, 3)} = {fx(k_val, 2)} W/(m²·K)"
        )
    n += 1
    if mode == "composite":
        head = (
            f"含中涂（分块样板合成），整体太阳光反射比 TSR = {fx(tsr_face, 3)} + (1−{fx(tsr_face, 3)})×{tau}×{fx(tsr_mid, 3)}"
            f" = {fx(tsr_total, 4)}；"
        )
    else:
        head = f"单层涂料，太阳光反射比 TSR = {fx(tsr_face, 3)}（检测报告值）；"
    if source == "tsr":
        tail = f"污染后实测 γc = {fx(tsr_poll, 4)}；ρc = 1−γc = {fx(rho_c, 4)}"
    elif source == "rate":
        tail = f"按变化率 γc = {fx(tsr_total, 4)}×(1−{fx(pollution.get('rate_percent'), 1)}%) = {fx(tsr_poll, 4)}；ρc = 1−γc = {fx(rho_c, 4)}"
    else:
        a_txt = "1.0（ρ≥0.5 取 1.0）" if capped else f"11.384×({fx(rho_before * 100, 1)})^−0.6241 = {fx(a_val, 4)}"
        tail = (
            f"按{('DBJ 13-62-2019 附录 H.0.1' if std == STD_FJ else 'JGJ/T 359-2015 附录 B.0.1')}估算："
            f"ρ = 1−{fx(tsr_total, 3)} = {fx(rho_before, 4)}；a = {a_txt}；ρc = ρ·a = {fx(rho_c, 4)}"
        )
    steps.append(head + tail)

    n += 1
    if precalc:
        steps.append("未查表（仅中间量模式，查表按上传的地方标准原文人工取值）")
    elif std == STD_JGJ:
        steps.append(
            f"查表 C.0.{'1' if element == '外墙' else '2'}：{zone}，K={fx(k_val, 2)} 落 {q['k_band'] or '超表'} 档，"
            f"ρc={fx(rho_c, 3)} 落 {q['rho_band']} 档 → Req = {fx(req, 2) if req is not None else '超表'}"
        )
    else:
        steps.append(
            f"查 DBJ 13-62-2019 表 4.1.14（不分墙面与屋面）：ρ′={fx(rho_c, 3)} 落 {q['rho_band']} 档 → "
            f"当量附加热阻 = {fx(req, 2) if req is not None else '超表'}"
        )

    if std == STD_JGJ and k_prime is not None and k_val:
        n += 1
        steps.append(
            f"计入涂料层后各层热阻和 {fx(sum_r, 4)} + {fx(req, 2)} = {fx(sum_r_with_req, 4)}；"
            f"传热系数 K′ = 1/(0.15 + {fx(sum_r_with_req, 4)}) = {fx(k_prime, 2)} W/(m²·K)，"
            f"较无涂料降低 {fx(k_val - k_prime, 2)}（{fx((k_val - k_prime) / k_val * 100, 1)}%，以无涂料 K 为分母）"
        )

    if precalc:
        return {
            "ok": True,
            "mode": "precalc",
            "project": project,
            "standard": std,
            "zone": zone,
            "zone_source": zone_source,
            "city": city_info,
            "element": element,
            "coating": {
                "mode": mode, "tsr_face": tsr_face, "tsr_mid": tsr_mid,
                "tau": tau, "tsr_total": round(tsr_total, 6),
            },
            "pollution": {
                "source": source,
                "rate_percent": pollution.get("rate_percent") if source == "rate" else None,
                "tsr_polluted": round(tsr_poll, 6),
                "rho_before": round(rho_before, 6),
                "a": round(a_val, 6) if a_val is not None else None,
                "a_capped": capped,
                "rho_c": round(rho_c, 6),
            },
            "layers": layers_out,
            "wall": {
                "sum_r": round(sum_r, 6) if sum_r is not None else None,
                "r_surf": R_SURF,
                "r0": round(sum_r + R_SURF, 6) if sum_r is not None else None,
                "k": round(k_val, 6) if k_val is not None else None,
            },
            "display": {
                "tsr_total": fx(tsr_total, 4),
                "rho_c": fx(rho_c, 4),
                "sum_r": fx(sum_r, 4),
                "r0": fx(sum_r + R_SURF, 3) if sum_r is not None else "—",
                "k": fx(k_val, 2),
            },
            "steps": steps,
            "warnings": warnings,
            "report": (
                f"{project} 中间量计算\n"
                + ("=" * 46) + "\n"
                + f"整体太阳光反射比 TSR = {fx(tsr_total, 4)}\n"
                + f"污染后反射比 γc = {fx(tsr_poll, 4)}；污染修正后吸收系数 ρc = {fx(rho_c, 4)}\n"
                + (
                    f"墙体 ΣR = {fx(sum_r, 4)}；R₀ = {fx(sum_r + R_SURF, 3)}；无涂料 K = {fx(k_val, 2)} W/(m²·K)\n"
                    if sum_r is not None else "（未提供墙体构造，未算 K）\n"
                )
                + "查表数值请按用户上传的地方标准原文人工取值。"
            ),
        }

    report = build_report(
        project=project, std=std, zone=zone, element=element, mode=mode,
        tsr_face=tsr_face, tsr_mid=tsr_mid, tau=tau, tsr_total=tsr_total,
        source=source, rate_percent=pollution.get("rate_percent"), tsr_poll=tsr_poll,
        rho_before=rho_before, a_val=a_val, capped=capped, rho_c=rho_c,
        layers=layers_out, sum_r=sum_r, k_val=k_val, q=q, req=req,
        sum_r_with_req=sum_r_with_req, k_prime=k_prime,
        ins_name=ins_name, ins_lam=ins_lam, ins_alpha=ins_alpha,
        equiv_mm=equiv_mm, need_mm=need_mm, gap=gap, d_req=d_req, d_k=d_k,
        verdict=verdict, verdict_code=verdict_code,
        city_info=city_info, zone_source=zone_source,
    )

    return {
        "ok": True,
        "project": project,
        "standard": std,
        "standard_name": STANDARDS[std]["name"],
        "zone": zone,
        "zone_source": zone_source,
        "city": city_info,
        "element": element,
        "coating": {
            "mode": mode,
            "tsr_face": tsr_face,
            "tsr_mid": tsr_mid,
            "tau": tau,
            "tsr_total": round(tsr_total, 6),
        },
        "pollution": {
            "source": source,
            "rate_percent": pollution.get("rate_percent") if source == "rate" else None,
            "tsr_polluted": round(tsr_poll, 6),
            "rho_before": round(rho_before, 6),
            "a": round(a_val, 6) if a_val is not None else None,
            "a_capped": capped,
            "rho_c": round(rho_c, 6),
        },
        "layers": layers_out,
        "wall": {
            "sum_r": round(sum_r, 6) if sum_r is not None else None,
            "r_surf": R_SURF,
            "r0": round(sum_r + R_SURF, 6) if sum_r is not None else None,
            "k": round(k_val, 6) if k_val is not None else None,
        },
        "lookup": {
            "k_band": q["k_band"],
            "rho_band": q["rho_band"],
            "req": req,
            "why": q["why"],
        },
        "result": {
            "req": req,
            "sum_r_with_req": round(sum_r_with_req, 6) if sum_r_with_req is not None else None,
            "k_prime": round(k_prime, 6) if k_prime is not None else None,
            "k_drop": round(k_val - k_prime, 6) if (k_val and k_prime) else None,
            "k_drop_pct": round((k_val - k_prime) / k_val * 100, 4) if (k_val and k_prime) else None,
            "equiv_insulation_mm": round(equiv_mm, 2) if equiv_mm is not None else None,
            "gap": round(gap, 4) if gap is not None else None,
            "need_insulation_mm": round(need_mm, 2) if need_mm is not None else None,
        },
        "display": {
            "sum_r": fx(sum_r, 3),
            "k": fx(k_val, 2),
            "rho_c": fx(rho_c, 3),
            "req": fx(req, 2),
            "sum_r_with_req": fx(sum_r_with_req, 3),
            "k_prime": fx(k_prime, 2),
        },
        "verdict": verdict,
        "verdict_code": verdict_code,
        "design": {"req": d_req, "k_limit": d_k},
        "steps": steps,
        "warnings": warnings,
        "report": report,
    }


def build_report(**s) -> str:
    L: list[str] = []
    sep = "=" * 46
    line = "-" * 46
    is_fj = s["std"] == STD_FJ
    city_info = s.get("city_info")
    L.append(f"{s['project']} 建筑反射隔热涂料{'当量附加热阻' if is_fj else '等效热阻'}计算书")
    L.append(sep)
    L.append(f"计算标准：{s['std']}")
    if not is_fj:
        L.append(f"气候区：{s['zone']}    部位：{s['element']}")
        if city_info is not None:
            if s.get("zone_source") == "city":
                L.append(
                    f"  依据 GB 50176-2016 附录 A：{city_label(city_info)} 属"
                    f"{city_info['zone_name']}（{city_info['code']}）→ {city_info['basis_text']}"
                    + (f"；对应查表气候区「{city_info['lookup_zone']}」" if city_info.get("lookup_zone") else "")
                )
            else:
                L.append(
                    f"  （项目地 {city_label(city_info)} 按 GB 50176-2016 附录 A 属"
                    f"{city_info['zone_name']}（{city_info['code']}）；本次按给定气候区「{s['zone']}」计算）"
                )
    else:
        L.append(f"计算部位：{s['element']}（表 4.1.14 不分墙面与屋面，本工具按外墙取值）")
    L.append("涂料配置：" + ("反射隔热中涂 + 面漆（复合体系，按分块样板合成估算）" if s["mode"] == "composite" else "单层面漆（不含中涂）"))
    L.append("")

    CN = "一二三四五六七八九十"

    def auth() -> str:
        return CN[sec_no - 1]

    sec_no = 0
    if not is_fj:
        sec_no += 1
        L.append("一、墙体（不含反射隔热涂料层）热工计算")
        L.append(line)
        for lay in s["layers"]:
            mark = "（厚度反推）" if "thickness_mm" in (lay.get("derived") or []) else ""
            L.append(
                f"  {lay['name']}　δ={lay['thickness_mm']:g} mm{mark}　λ={lay['lambda']:g}　α={lay['alpha']:g}　R={lay['r']:.4f}"
            )
        if any("thickness_mm" in (lay.get("derived") or []) for lay in s["layers"]):
            L.append("  注：标「厚度反推」的构造层未给厚度，按该层热阻 r 反推 δ = r·λ·α·1000；厚度为反推值，请核对。")
        L.append(f"内表面换热阻 Ri = 0.11；外表面换热阻 Re = 0.04")
        L.append(f"墙体总热阻 R₀ = Ri + ΣR + Re = 0.11 + {s['sum_r']:.4f} + 0.04 = {s['sum_r'] + R_SURF:.3f} (m²·K)/W")
        L.append(f"无涂料传热系数 K = 1/R₀ = {s['k_val']:.2f} W/(m²·K)")
        L.append("")

    sec_no += 1
    L.append(f"{auth()}、污染修正后太阳辐射吸收系数")
    L.append(line)
    if s["mode"] == "composite":
        L.append(f"面漆 TSR = {s['tsr_face']:.3f}；中涂 TSR = {s['tsr_mid']:.3f}；面漆透射比 τ = {s['tau']}")
        L.append(f"整体太阳光反射比 TSR = {s['tsr_face']:.3f} + (1−{s['tsr_face']:.3f})×{s['tau']}×{s['tsr_mid']:.3f} = {s['tsr_total']:.4f}")
        L.append("（中涂、面漆 TSR 分别取自两块独立样板，本值为合成估算，建议以复合样板实测值替代）")
    else:
        L.append(f"单层涂料太阳光反射比 TSR = {s['tsr_face']:.3f}（检测报告值）")
    if s["source"] == "tsr":
        L.append(f"污染后太阳光反射比 γc = {s['tsr_poll']:.4f}（检测报告实测值）")
    elif s["source"] == "rate":
        L.append(
            f"污染后太阳光反射比 γc = TSR × (1 − 变化率) = {s['tsr_total']:.4f} × (1 − {float(s['rate_percent']):g}%) = {s['tsr_poll']:.4f}"
        )
    else:
        L.append("无污染后实测数据，按" + ("DBJ 13-62-2019 附录 H.0.1" if is_fj else "JGJ/T 359-2015 附录 B.0.1") + " 估算：")
        L.append(f"  污染前吸收系数 ρ = 1 − TSR = 1 − {s['tsr_total']:.3f} = {s['rho_before']:.4f}")
        if s["capped"]:
            L.append("  污染修正系数 a = 1.0（福建规定 ρ≥0.5 时取 1.0）")
        else:
            L.append(f"  污染修正系数 a = 11.384 × (ρ×100)^−0.6241 = {s['a_val']:.4f}")
        L.append(f"  污染后吸收系数 ρc = ρ × a = {s['rho_c']:.4f}（估算值，非实测）")
    L.append(f"污染修正后太阳辐射吸收系数 {'ρ′' if is_fj else 'ρc'} = {s['rho_c']:.4f}")
    L.append("")

    sec_no += 1
    L.append(f"{auth()}、{'查表确定当量附加热阻' if is_fj else '查表确定等效热阻'}")
    L.append(line)
    if is_fj:
        L.append("依据 DBJ 13-62-2019 表 4.1.14（不分墙面与屋面，仅按 ρ′ 取值）")
        L.append(f"污染修正后太阳辐射吸收系数 ρ′ = {s['rho_c']:.3f}，落在 {s['q']['rho_band']} 区间。")
    else:
        L.append(f"依据 JGJ/T 359-2015 表 C.0.{'1' if s['element'] == '外墙' else '2'}")
        L.append(f"K = {s['k_val']:.2f} W/(m²·K)，落在 {s['q']['k_band'] or '超表'} 区间；ρc = {s['rho_c']:.3f}，落在 {s['q']['rho_band']} 区间。")
    if s["req"] is not None:
        L.append(f"{'当量附加热阻' if is_fj else '等效热阻 Req'} = {s['req']:.2f} (m²·K)/W")
    else:
        L.append(f"查表结果：{s['q']['rho_band']}（{s['q']['why'] or '超表'}）")
    L.append("")

    if not is_fj and s["k_prime"] is not None:
        sec_no += 1
        L.append(f"{auth()}、计入等效热阻后的传热系数")
        L.append(line)
        L.append(f"各层热阻和（包含涂料层）ΣR′ = ΣR + Req = {s['sum_r']:.4f} + {s['req']:.2f} = {s['sum_r_with_req']:.4f} (m²·K)/W")
        L.append(f"传热系数 K′ = 1/(Ri + Re + ΣR′) = 1/(0.15 + {s['sum_r_with_req']:.4f}) = {s['k_prime']:.2f} W/(m²·K)")
        L.append(f"较无涂料状态降低 {s['k_val'] - s['k_prime']:.2f} W/(m²·K)，降幅 {(s['k_val'] - s['k_prime']) / s['k_val'] * 100:.1f}%（以无涂料 K 为分母）。")
        L.append("")

    if s["req"] is not None and s["equiv_mm"] is not None:
        sec_no += 1
        L.append(f"{auth()}、可替代保温层厚度")
        L.append(line)
        L.append(
            f"δ = Req·λ·α = {s['req']:.2f}×{s['ins_lam']:g}×{s['ins_alpha']:g} = {s['equiv_mm']:.1f} mm"
            + (f"（{s['ins_name']}）" if s["ins_name"] else "")
        )
        L.append("")

    sec_no += 1
    L.append(f"{auth()}、结论")
    L.append(line)
    L.append(s["verdict"] + "。")
    L.append("")
    L.append("说明：本计算为方案阶段简单估算，依据规定性指标法取等效热阻；")
    L.append("      等效热阻与太阳辐射吸收系数不得重复计算。正式报审须由设计院按完整模型复核。")
    return "\n".join(L)


# ---------------------------------------------------------------------------
# HTML 计算书（样式与网页计算器同源：同一套 :root 变量、.card / .res / .steps / .verdict）
# ---------------------------------------------------------------------------
_HTML_CSS = """
  :root{
    --bg:#f4f6f8; --card:#fff; --line:#dfe4ea; --line2:#eef1f4;
    --txt:#1c2530; --txt2:#5b6b7c; --txt3:#8c9aa8;
    --brand:#0f5b8f; --brand-l:#e8f1f8; --brand-d:#0a436b;
    --ok:#1a7f4b; --ok-l:#e7f5ed; --warn:#b45309; --warn-l:#fdf3e3;
    --bad:#b42318; --bad-l:#fdecea;
    --mono:ui-monospace,SFMono-Regular,Menlo,Consolas,"Courier New",monospace;
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    font-family:"Microsoft YaHei","PingFang SC","Hiragino Sans GB",-apple-system,sans-serif;
    background:var(--bg); color:var(--txt); font-size:14px; line-height:1.6;
    padding:24px 20px 60px;
  }
  .wrap{max-width:1180px;margin:0 auto}
  header{margin-bottom:20px}
  h1{font-size:21px;font-weight:600;letter-spacing:.3px}
  h1 span{font-size:13px;font-weight:400;color:var(--txt3);margin-left:10px;letter-spacing:0}
  .sub{font-size:12.5px;color:var(--txt2);margin-top:6px}
  .grid{display:grid;grid-template-columns:1fr;gap:16px;align-items:start}
  .card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 20px}
  .card h2{font-size:14px;font-weight:600;color:var(--brand-d);margin-bottom:14px;display:flex;align-items:center;gap:8px}
  .card h2 i{
    display:inline-flex;align-items:center;justify-content:center;width:20px;height:20px;border-radius:5px;
    background:var(--brand);color:#fff;font-size:11px;font-style:normal;font-weight:700;flex:none
  }
  .card h2 em{font-style:normal;font-weight:500;font-size:12px;color:#7b8b9c}

  .layers{width:100%;border-collapse:collapse;font-size:13px;table-layout:fixed}
  .layers th{
    background:#f7f9fb;font-weight:600;font-size:12px;color:var(--txt2);
    padding:9px 6px;border-bottom:1px solid var(--line);text-align:center;white-space:nowrap
  }
  .layers td{padding:5px 4px;border-bottom:1px solid var(--line2);text-align:center}
  .layers tr:last-child td{border-bottom:none}
  .layers .c-num{text-align:right;font-family:var(--mono)}
  .layers .c-r{font-family:var(--mono);font-weight:600;color:var(--brand-d)}
  .layers .c-d{font-family:var(--mono);color:var(--txt2)}
  .tag{
    display:inline-block;margin-left:5px;padding:0 5px;border-radius:4px;font-size:10.5px;line-height:1.7;
    background:var(--warn-l);color:#8a4a06;border:1px solid #f5d9a8;font-family:"Microsoft YaHei",sans-serif
  }

  .res{display:grid;grid-template-columns:repeat(4,1fr);gap:1px;background:var(--line);border-radius:9px;overflow:hidden;border:1px solid var(--line)}
  .res .cell{background:#fff;padding:13px 10px;text-align:center;position:relative}
  .res .k{font-size:11.5px;color:var(--txt3);margin-bottom:5px;letter-spacing:.2px;line-height:1.35}
  .res .v{font-size:22px;font-weight:600;font-family:var(--mono);color:var(--txt);line-height:1.15}
  .res .v small{font-size:11px;font-weight:400;color:var(--txt3);font-family:inherit;margin-left:2px}
  .res .cell.hl{background:var(--brand-l)}
  .res .cell.hl .v{color:var(--brand-d)}
  .res .cell.hl2{background:#eaf6ef}
  .res .cell.hl2 .v{color:var(--ok)}
  .res .cell.hl3{background:#fdf3e3}
  .res .cell.hl3 .v{color:#8a4a06}
  .res .cell.hl4{background:#fefaf3}
  .res .cell.hl4 .v{color:#a05c0a}
  .res .cell.mut .v{color:var(--txt2)}
  .res .cell.grp{border-top:2px solid #c9d6e2}
  .res.compact{grid-template-columns:repeat(2,1fr);max-width:560px;margin:0 auto}
  .res.compact .cell.grp{border-top:none}

  .steps{margin-top:16px;border-top:1px solid var(--line2);padding-top:14px}
  .step{display:flex;gap:10px;font-size:12.5px;margin-bottom:9px;align-items:flex-start}
  .step .n{
    flex:none;width:18px;height:18px;border-radius:50%;background:var(--brand-l);
    color:var(--brand);font-size:10.5px;font-weight:700;display:flex;
    align-items:center;justify-content:center;margin-top:1px
  }
  .step .t{color:var(--txt2);line-height:1.55}
  .step code{font-family:var(--mono);background:#f4f6f8;padding:1px 5px;border-radius:4px;color:var(--brand-d);font-size:12px}

  .verdict{margin-top:14px;padding:12px 14px;border-radius:8px;font-size:13px;line-height:1.6;display:flex;gap:9px;align-items:flex-start}
  .verdict .ico{flex:none;font-size:15px;line-height:1.4}
  .verdict.ok{background:var(--ok-l);color:#0f5c36;border:1px solid #bfe3ce}
  .verdict.warn{background:var(--warn-l);color:#8a4a06;border:1px solid #f5d9a8}
  .verdict.bad{background:var(--bad-l);color:#8f1d14;border:1px solid #f5c6c2}

  .tipbox{
    display:flex;gap:8px;align-items:flex-start;
    padding:10px 12px;margin-bottom:13px;border-radius:8px;
    font-size:12px;line-height:1.65
  }
  .tipbox:last-child{margin-bottom:0}
  .tipbox .tico{flex:none;font-size:13px;line-height:1.4}
  .tipbox.warn{background:var(--warn-l);border:1px solid #f5d9a8;color:#8a4a06}
  .tipbox.info{background:var(--brand-l);border:1px solid #b9d5e8;color:var(--brand-d)}
  .tipbox b{font-weight:600}

  .metaline{font-size:12.5px;color:var(--txt2);line-height:1.8}
  .metaline b{color:var(--txt);font-weight:600}
  .metaline .mono{font-family:var(--mono)}

  #report{
    font-family:var(--mono);font-size:12px;line-height:1.75;white-space:pre-wrap;
    background:#fbfcfd;border:1px solid var(--line);border-radius:8px;
    padding:16px;max-height:460px;overflow:auto;color:#26313d;
  }

  .stdnote{font-size:11.5px;color:var(--txt3);margin-top:14px;padding-top:12px;border-top:1px dashed var(--line);line-height:1.7}
  .stdnote b{color:var(--txt2);font-weight:600}

  .watermark{
    margin:36px auto 0;padding-top:16px;text-align:center;
    font-size:12.5px;line-height:1.9;letter-spacing:.4px;
    color:rgba(28,37,48,.34);
    user-select:none;pointer-events:none;
  }
  .watermark .wm-line{display:block}
  .watermark .wm-line.wm-hidden{opacity:0;visibility:hidden}

  @media(max-width:900px){.res{grid-template-columns:repeat(2,1fr)}}
  @media(max-width:760px){
    body{padding:14px 12px 40px}
    .wrap{max-width:none}
    h1{font-size:17px;line-height:1.4}
    h1 span{display:block;margin:4px 0 0;font-size:11.5px}
    .sub{font-size:11.5px;line-height:1.6;margin-top:8px}
    .card{padding:14px 13px;border-radius:9px}
    .card h2{font-size:13.5px;margin-bottom:12px;flex-wrap:wrap;row-gap:4px}
    .card h2 em{width:100%;margin-left:0;font-size:11.5px}
    .res .cell{padding:11px 7px}
    .res .k{font-size:10.5px;line-height:1.3}
    .res .v{font-size:18px}
    .res .v small{font-size:10px}
    .res.compact{max-width:none}
    .step{font-size:12px;gap:8px;margin-bottom:11px}
    .step .t{line-height:1.65}
    .step code{font-size:11.5px;word-break:break-all}
    .verdict{font-size:12.5px;padding:11px 12px}
    .tipbox{padding:10px 11px;font-size:11.5px;gap:7px}
    .metaline{font-size:12px}
    #report{font-size:12px;padding:12px;max-height:360px;overflow-x:auto}
    .stdnote{font-size:10.5px;line-height:1.75}
    .watermark{font-size:10.5px}

    /* ---- 构造层表格 → 卡片式堆叠（同网页计算器） ---- */
    .layers{display:block;table-layout:auto}
    .layers thead{display:none}
    .layers tbody{display:block}
    .layers tr{
      display:grid;grid-template-columns:1fr 1fr;gap:0;
      padding:11px 12px;margin:0 0 -1px;
      border:1px solid var(--line);border-radius:9px;
      background:#fff;position:relative;
    }
    .layers tr + tr{margin-top:9px}
    .layers td{display:flex;flex-direction:column;gap:4px;border:none;padding:4px 0;text-align:left}
    .layers td::before{
      content:attr(data-l);font-size:10.5px;color:var(--txt3);font-weight:500;letter-spacing:.2px;
    }
    .layers td:empty{display:none}
    .layers td:nth-child(1){grid-column:1/-1;padding-left:0;padding-right:0;font-size:13.5px;font-weight:600}
    .layers td:nth-child(1)::before{content:none}
    .layers td:nth-child(2)::before{content:'厚度 δ (mm)'}
    .layers td:nth-child(3)::before{content:'导热系数 λ W/(m·K)'}
    .layers td:nth-child(4)::before{content:'修正系数 α'}
    .layers td:nth-child(5)::before{content:'热阻 R (m²·K)/W'}
    .layers td.c-r,.layers td.c-d{background:#f7f9fb;border-radius:6px;padding:6px 8px;font-size:14px;text-align:left}
  }
  @media(max-width:380px){
    .res .v{font-size:16px}
    .card{padding:12px 10px}
  }
  @media print{
    body{background:#fff;padding:0;font-size:12px}
    .tipbox,.stdnote{display:none!important}
    .card{border:1px solid #ccc;break-inside:avoid;box-shadow:none}
    .res .cell{break-inside:avoid}
    .steps .step{break-inside:avoid}
    #report{max-height:none;overflow:visible}
    .watermark{margin-top:24px;color:rgba(28,37,48,.45);opacity:1}
    .watermark .wm-line.wm-hidden{opacity:0;visibility:hidden}
  }
"""

_HTML_HEAD_COMMENT = """<!--
  建筑反射隔热涂料 · 等效热阻计算书（由 reflective-thermal-expert 脚本生成）
  Copyright (C) 2026 刘鑫源 / 三棵树涂料股份有限公司 <xinyuan_liu@qq.com>

  This program is free software: you can redistribute it and/or modify
  it under the terms of the GNU Affero General Public License as published
  by the Free Software Foundation, either version 3 of the License, or
  (at your option) any later version.

  This program is distributed in the hope that it will be useful,
  but WITHOUT ANY WARRANTY; without even the implied warranty of
  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
  GNU Affero General Public License for more details.

  You should have received a copy of the GNU Affero General Public License
  along with this program.  If not, see <https://www.gnu.org/licenses/>.
-->"""

_STDNOTE_JGJ = (
    "① 墙体总热阻 R₀ = Ri + ΣR + Re，Ri=0.11、Re=0.04，故 K = 1/(0.15+ΣR)。"
    "② 不勾中涂：TSR 直接取检测报告值。勾选中涂：TSR(总) = TSR(面) + (1−TSR(面))·τ·TSR(中)，τ 默认 0.5。"
    "③ 污染修正后 ρc = 1 − γc（附录 B.0.2）；若改用吸收系数法，ρc = ρ·a，a = 11.384(ρ×100)^−0.6241。"
    "④ 计入方式 K′ = 1/(Ri+Re+ΣR+Req) = 1/(Req + 1/K)（规程 5.3.2）。"
    "⑤ 可替代厚度 δ = Req·λ·α。"
)
_STDNOTE_FJ = (
    "① 福建地标按附录 H 修正吸收系数后，直接查表 4.1.14 得当量附加热阻，<b>不计算墙体热阻与 K 值</b>。"
    "② ρ′ ≤ 0.40 → 0.20 (m²·K)/W；0.40 &lt; ρ′ ≤ 0.60 → 0.15 (m²·K)/W；ρ′ &gt; 0.60 超出表格。"
    "③ 污染修正系数 a = 11.384(ρ×100)^−0.6241，且 <b>ρ ≥ 0.5 时取 a = 1.0</b>（附录 H.0.1，行标无此上限）。"
    "④ 表 4.1.14 中反射隔热外饰面对<b>屋面与外墙同值</b>，同一 ρ′ 取值相同；屋面实际多走遮阳构造/种植层/蓄水层，故本工具福建模式只算外墙。"
    "⑤ 可替代厚度 δ = 当量附加热阻·λ·α。"
)

_VERDICT_ICON = {"fully_replace": "✓", "k_ok": "✓", "partial": "!", "k_fail": "!", "out_of_table": "!", "precalc": "i"}


def _esc(value) -> str:
    return _html.escape("" if value is None else str(value), quote=True)


def _warn_class(code: str) -> str:
    return "info" if code in ("composite_estimate", "estimate_used", "zone_city_mismatch") else "warn"


def build_html(res: dict) -> str:
    """把 calculate() 的返回 dict 渲染成自包含 HTML 计算书。"""
    e = _esc
    is_fj = res.get("standard") == STD_FJ
    std_name = res.get("standard_name") or res.get("standard") or ""
    precalc = res.get("mode") == "precalc"
    zone = res.get("zone")
    city_info = res.get("city")
    disp = res.get("display") or {}
    cw = res.get("coating") or {}
    warnings = res.get("warnings") or []
    verdict = res.get("verdict") or ""
    vcode = res.get("verdict_code") or ""
    today = date.today().isoformat()

    # ---------- 头部 ----------
    head_title = "建筑反射隔热涂料 · 等效热阻计算书"
    parts: list[str] = []
    parts.append("<!DOCTYPE html>")
    parts.append('<html lang="zh-CN">')
    parts.append("<head>")
    parts.append('<meta charset="UTF-8">')
    parts.append('<meta name="viewport" content="width=device-width, initial-scale=1.0">')
    parts.append(f"<title>{e(res.get('project') or '项目')} · 等效热阻计算书</title>")
    parts.append(_HTML_HEAD_COMMENT)
    parts.append("<style>" + _HTML_CSS + "</style>")
    parts.append("</head>")
    parts.append("<body>")
    parts.append('<div class="wrap">')
    parts.append("<header>")
    parts.append(f"<h1>{head_title}<span>{e(std_name)}</span></h1>")
    if is_fj:
        parts.append(
            '<div class="sub">涂料污染修正后太阳辐射吸收系数 ρ′ → 按 DBJ 13-62-2019 表 4.1.14 '
            "直接查得当量附加热阻（不分墙面与屋面，不折算 K′）。</div>"
        )
    else:
        parts.append(
            '<div class="sub">无涂料墙体 K 值 → 涂料污染修正后太阳辐射吸收系数 ρc → '
            "按气候区查表得等效热阻 Req → 折算 K′。</div>"
        )
    parts.append("</header>")
    parts.append('<div class="grid">')
    card_no = 0

    def _next_no() -> int:
        nonlocal card_no
        card_no += 1
        return card_no

    # ---------- 卡片：项目与输入 ----------
    parts.append('<div class="card">')
    parts.append(f'<h2><i>{_next_no()}</i>项目与输入<em>计算依据、项目地、涂料配置</em></h2>')
    meta: list[str] = []
    meta.append(f"<div>项目名称：<b>{e(res.get('project') or '项目')}</b></div>")
    meta.append(f"<div>计算标准：<b>{e(std_name)}</b></div>")
    if not is_fj:
        meta.append(f"<div>气候区：<b>{e(zone or '—')}</b>　计算部位：<b>{e(res.get('element') or '外墙')}</b></div>")
        if city_info is not None:
            line = (
                f"<div>项目地：<b>{e(city_label(city_info))}</b>　"
                f"GB 50176-2016 附录 A 区属：<b>{e(city_info['zone_name'])}（{e(city_info['code'])}）</b>"
            )
            if res.get("zone_source") == "city":
                line += f"　→ 查表气候区 <b>{e(city_info.get('lookup_zone') or '—')}</b>"
                line += f"<div style=\"color:var(--txt3);font-size:11.5px\">依据：{e(city_info['basis_text'])}</div>"
            else:
                line += (
                    "<div style=\"color:var(--txt3);font-size:11.5px\">"
                    f"（本次按给定气候区「{e(zone or '')}」计算）</div>"
                )
            meta.append(line)
    else:
        meta.append(f"<div>计算部位：<b>{e(res.get('element') or '外墙')}</b>（表 4.1.14 不分墙面与屋面，本工具按外墙取值）</div>")
    cfg = "反射隔热中涂 + 面漆（复合体系，按分块样板合成估算）" if cw.get("mode") == "composite" else "单层面漆（不含中涂）"
    meta.append(f"<div>涂料配置：<b>{e(cfg)}</b></div>")
    parts.append('<div class="metaline">' + "".join(meta) + "</div>")
    parts.append("</div>")

    # ---------- 卡片：构造层（仅行标且有构造层） ----------
    layers = res.get("layers") or []
    if not is_fj and layers:
        parts.append('<div class="card">')
        parts.append(f'<h2><i>{_next_no()}</i>墙体构造层<em>不含反射隔热涂料层；标「反推」者为按热阻反推的厚度</em></h2>')
        parts.append('<table class="layers">')
        parts.append(
            "<thead><tr>"
            '<th style="width:30%">材料</th>'
            '<th style="width:15%">厚度 δ (mm)</th>'
            '<th style="width:13%">λ W/(m·K)</th>'
            '<th style="width:11%">α</th>'
            '<th style="width:15%">热阻 R (m²·K/W)</th>'
            "</tr></thead><tbody>"
        )
        any_derived = False
        for lay in layers:
            derived = lay.get("derived") or []
            is_derived = "thickness_mm" in derived
            any_derived = any_derived or is_derived
            tag = '<span class="tag">反推</span>' if is_derived else ""
            parts.append(
                "<tr>"
                f'<td data-l="材料">{e(lay.get("name"))}</td>'
                f'<td class="c-d" data-l="厚度">{lay.get("thickness_mm", 0):g}{tag}</td>'
                f'<td class="c-d" data-l="λ">{lay.get("lambda", 0):g}</td>'
                f'<td class="c-d" data-l="α">{lay.get("alpha", 0):g}</td>'
                f'<td class="c-r" data-l="R">{lay.get("r", 0):.4f}</td>'
                "</tr>"
            )
        parts.append("</tbody></table>")
        if any_derived:
            parts.append(
                '<div class="metaline" style="margin-top:10px;color:var(--txt3);font-size:11.5px">'
                "注：标「反推」的构造层未给厚度，按该层热阻 r 反推 δ = r·λ·α·1000；厚度为反推值，请核对。"
                "</div>"
            )
        parts.append("</div>")

    # ---------- 卡片：计算结果 ----------
    parts.append('<div class="card">')
    parts.append(f'<h2><i>{_next_no()}</i>计算结果<em>查表值与折算结果</em></h2>')
    if not is_fj:
        cells = [
            ("Ri 内表面换热阻", disp.get("ri", f"{RI:g}"), "", "mut", ""),
            ("Re 外表面换热阻", disp.get("re", f"{RE:g}"), "", "mut", ""),
            ("ΣR 各层热阻和", disp.get("sum_r", "—"), "", "", ""),
            ("K 无涂料传热系数", disp.get("k", "—"), "W/(m²·K)", "", ""),
            ("ρc 吸收系数", disp.get("rho_c", "—"), "", "grp hl", ""),
            ("Req 等效热阻", disp.get("req", "—"), "(m²·K)/W", "grp hl2", ""),
            ("ΣR′ 含涂料层热阻和", disp.get("sum_r_with_req", "—"), "", "grp hl4", ""),
            ("K′ 传热系数", disp.get("k_prime", "—"), "W/(m²·K)", "grp hl3", ""),
        ]
        parts.append('<div class="res">')
        for label, val, unit, cls, _ in cells:
            unit_html = f"<small>{e(unit)}</small>" if unit else ""
            parts.append(
                f'<div class="cell {cls}"><div class="k">{e(label)}</div>'
                f'<div class="v">{e(val)}{unit_html}</div></div>'
            )
        parts.append("</div>")
    else:
        cells = [
            ("ρ′ 污染修正后吸收系数", disp.get("rho_c", "—"), "", "hl", ""),
            ("当量附加热阻", disp.get("req", "—"), "(m²·K)/W", "hl2", ""),
        ]
        parts.append('<div class="res compact">')
        for label, val, unit, cls, _ in cells:
            unit_html = f"<small>{e(unit)}</small>" if unit else ""
            parts.append(
                f'<div class="cell {cls}"><div class="k">{e(label)}</div>'
                f'<div class="v">{e(val)}{unit_html}</div></div>'
            )
        parts.append("</div>")

    steps = res.get("steps") or []
    if steps:
        parts.append('<div class="steps">')
        for i, st in enumerate(steps, 1):
            parts.append(
                f'<div class="step"><div class="n">{i}</div><div class="t">{e(st)}</div></div>'
            )
        parts.append("</div>")

    if verdict:
        cls = "warn" if vcode in ("out_of_table", "precalc", "no_design_target") else (
            "bad" if vcode == "k_fail" else ("ok" if vcode in ("fully_replace", "k_ok") else "warn")
        )
        icon = _VERDICT_ICON.get(vcode, "i")
        parts.append(
            f'<div class="verdict {cls}"><div class="ico">{icon}</div>'
            f"<div>{e(verdict)}。</div></div>"
        )
    parts.append("</div>")

    # ---------- 卡片：提醒（warnings） ----------
    if warnings:
        parts.append('<div class="card">')
        parts.append(f'<h2><i>{_next_no()}</i>提醒与口径<em>计算前请核对以下事项</em></h2>')
        for w in warnings:
            code = str(w.get("code") or "")
            parts.append(
                f'<div class="tipbox {_warn_class(code)}"><div class="tico">i</div>'
                f"<div><b>{e(code)}</b>：{e(w.get('message'))}</div></div>"
            )
        parts.append("</div>")

    # ---------- 卡片：计算书全文 ----------
    if res.get("report"):
        parts.append('<div class="card">')
        parts.append(f'<h2><i>{_next_no()}</i>计算书全文<em>可直接粘贴进方案</em></h2>')
        parts.append(f'<div id="report">{e(res.get("report"))}</div>')
        parts.append("</div>")

    parts.append("</div>")  # /grid

    # ---------- 口径说明 ----------
    note = _STDNOTE_FJ if is_fj else _STDNOTE_JGJ
    parts.append(
        '<div class="stdnote">'
        f"<b>口径说明：</b>{note}<br>"
        "<b>注意：</b>等效热阻与太阳辐射吸收系数不得重复计算（GB 55015 / 各地方标准均有此限制）。"
        "本工具给出的是规定性指标法下的等效热阻，仅作方案阶段估算，正式报审须由设计院按完整模型复核。"
        "</div>"
    )

    # ---------- 水印 ----------
    parts.append(
        '<div class="watermark">'
        '<div class="wm-line">三棵树涂料股份有限公司</div>'
        '<div class="wm-line wm-hidden">开发者：刘鑫源 @ 三棵树涂料股份有限公司</div>'
        '<div class="wm-line wm-hidden">邮箱：xinyuan_liu@qq.com</div>'
        "</div>"
    )
    parts.append(f'<div class="stdnote" style="text-align:center;border-top:none;margin-top:6px">'
                 f"生成日期：{e(today)}　|　reflective-thermal-expert</div>")
    parts.append("</div>")  # /wrap
    parts.append("</body>")
    parts.append("</html>")
    return "\n".join(parts)


def _configure_streams() -> None:
    """把标准流固定为 UTF-8。

    Windows 默认代码页（cp936/gbk 等）输出 m²、·、中文时会抛
    UnicodeEncodeError；某些宿主也不注入 PYTHONUTF8。这里统一改写，
    失败（旧解释器/流被替换）时静默跳过。
    """
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except Exception:
            pass


def main(argv=None) -> int:
    _configure_streams()
    parser = argparse.ArgumentParser(description="反射隔热涂料等效热阻计算（JSON 输入 / JSON 输出）")
    parser.add_argument("--input", help="输入 JSON 文件路径；不给则由 --json 或 stdin 提供")
    parser.add_argument("--json", dest="json_inline", help="直接给一段 JSON 字符串（避免 shell 管道与引号转义问题）")
    parser.add_argument("--html-out", dest="html_out", help="把计算结果另存为自包含 HTML 计算书（写这个文件，其余不写）")
    parser.add_argument("--list-standards", action="store_true", help="列出内置标准")
    parser.add_argument("--list-materials", action="store_true", help="列出内置材料库")
    parser.add_argument("--lookup-city", dest="lookup_city", help="按 GB 50176-2016 附录 A 查城市热工设计区属，如 湖州")
    args = parser.parse_args(argv)

    if args.list_standards:
        print(json.dumps({"standards": [
            {"id": k, "name": v["name"], "scope": v["scope"], "elements": v["elements"]}
            for k, v in STANDARDS.items()
        ]}, ensure_ascii=False, indent=2))
        return 0
    if args.list_materials:
        print(json.dumps({"materials": [
            {"name": k, "lambda": v[0], "alpha": v[1]} for k, v in MATERIALS.items()
        ]}, ensure_ascii=False, indent=2))
        return 0
    if args.lookup_city:
        hit = resolve_city(args.lookup_city)
        if hit is None:
            print(json.dumps({
                "ok": False,
                "error": {
                    "code": "city_unknown",
                    "message": (
                        f"未能在 GB 50176-2016 附录 A 中识别城市「{args.lookup_city}」。"
                        "请换成省会等大城市名或直接给 zone（夏热冬冷 / 夏热冬暖(北区) / 夏热冬暖(南区)）。"
                    ),
                },
            }, ensure_ascii=False, indent=2))
            return 1
        print(json.dumps({"ok": True, "city": hit}, ensure_ascii=False, indent=2))
        return 0

    if args.json_inline:
        raw = args.json_inline
    elif args.input:
        try:
            with open(args.input, "r", encoding="utf-8-sig") as fh:
                raw = fh.read()
        except OSError as exc:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": str(exc)}}, ensure_ascii=False))
            return 1
        except UnicodeDecodeError:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": "输入文件不是 UTF-8 编码，请另存为 UTF-8 后重试"}}, ensure_ascii=False))
            return 1
    else:
        try:
            raw = sys.stdin.read()
        except UnicodeDecodeError:
            print(json.dumps({"ok": False, "error": {"code": "input_read_error", "message": "标准输入不是 UTF-8 编码，请改用 --input 或 --json 传入"}}, ensure_ascii=False))
            return 1
    if not raw.strip():
        print(json.dumps({"ok": False, "error": {"code": "input_empty", "message": "没有收到输入 JSON"}}, ensure_ascii=False))
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": {"code": "json_invalid", "message": str(exc)}}, ensure_ascii=False))
        return 1
    if not isinstance(payload, dict):
        print(json.dumps({"ok": False, "error": {"code": "json_invalid", "message": "顶层必须是 JSON 对象"}}, ensure_ascii=False))
        return 1

    try:
        result = calculate(payload)
    except CalcError as exc:
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False))
        return 1

    if args.html_out:
        try:
            html_text = build_html(result)
            out_path = os.path.abspath(args.html_out)
            parent = os.path.dirname(out_path)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(out_path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(html_text)
            result["html_out"] = out_path
        except OSError as exc:
            print(json.dumps({"ok": False, "error": {"code": "html_write_error", "message": f"写 HTML 计算书失败：{exc}"}}, ensure_ascii=False))
            return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

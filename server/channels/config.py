"""channels/config.py — 三通道配置装载（env > data/channels.json > mock）。

为什么每次调用都重读
--------------------
切 provider / 补密钥不该要求重启进程（launchd 托管服务的重启代价高）。
load_config() 无缓存：一次请求内多读一次文件是微不足道的开销，
换来的是「改 data/channels.json 立即生效」与「env 覆盖优先」的确定性。

配置优先级
----------
1. 环境变量 SESSIONHD_<SECTION>_PROVIDER（payout/logistics/sms）
   与各 provider 的字段 env（见 _ENV_MAP）。
2. data/channels.json（本机私有，不进 git；结构见 _default() 骨架）。
3. 内置默认：三条通道全部 mock —— 开箱可用，真实 provider 配齐即切。

data/channels.json 骨架（写全字段的示例）
-----------------------------------------
{
  "payout": {
    "provider": "wechat",
    "wechat": {
      "mchId": "", "appId": "", "serialNo": "",
      "privateKeyPath": "/path/apiclient_key.pem",
      "apiV3Key": "", "platformPublicKeyPath": "",
      "notifyUrl": "", "transferSceneId": "1000",
      "transferSceneReportInfos": []
    },
    "alipay": {
      "appId": "", "privateKeyPath": "/path/app_private.pem",
      "alipayPublicKeyPath": "", "gateway": "",
      "payeeIdentityType": "ALIPAY_LOGON_ID"
    }
  },
  "logistics": {
    "provider": "kuaidi100",
    "kuaidi100": {"key": "", "customer": "",
                  "callbackUrl": "", "salt": ""},
    "kdniao": {"ebusinessId": "", "appKey": "", "apiUrl": ""}
  },
  "sms": {
    "provider": "aliyun",
    "aliyun": {"accessKeyId": "", "accessKeySecret": "",
               "signName": "", "templateCode": "", "regionId": ""},
    "tencent": {"secretId": "", "secretKey": "", "sdkAppId": "",
                "signName": "", "templateId": "", "region": ""}
  }
}
"""
import json
import os

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
CONFIG_PATH = os.path.join(_ROOT, 'data', 'channels.json')

SECTION_PROVIDERS = ('mock', 'wechat', 'alipay')          # payout
SECTION_LOGISTICS = ('mock', 'kuaidi100', 'kdniao')
SECTION_SMS = ('mock', 'aliyun', 'tencent')

# env 覆盖表： (section, provider, 字段) -> env 名
_ENV_MAP = {
    ('payout', 'wechat', 'mchId'): 'SESSIONHD_WECHAT_MCH_ID',
    ('payout', 'wechat', 'appId'): 'SESSIONHD_WECHAT_APP_ID',
    ('payout', 'wechat', 'serialNo'): 'SESSIONHD_WECHAT_SERIAL_NO',
    ('payout', 'wechat', 'privateKeyPath'):
        'SESSIONHD_WECHAT_PRIVATE_KEY_PATH',
    ('payout', 'wechat', 'apiV3Key'): 'SESSIONHD_WECHAT_API_V3_KEY',
    ('payout', 'wechat', 'platformPublicKeyPath'):
        'SESSIONHD_WECHAT_PLATFORM_PUBLIC_KEY_PATH',
    ('payout', 'wechat', 'notifyUrl'): 'SESSIONHD_WECHAT_NOTIFY_URL',
    ('payout', 'wechat', 'transferSceneId'):
        'SESSIONHD_WECHAT_TRANSFER_SCENE_ID',
    ('payout', 'alipay', 'appId'): 'SESSIONHD_ALIPAY_APP_ID',
    ('payout', 'alipay', 'privateKeyPath'):
        'SESSIONHD_ALIPAY_PRIVATE_KEY_PATH',
    ('payout', 'alipay', 'alipayPublicKeyPath'):
        'SESSIONHD_ALIPAY_PUBLIC_KEY_PATH',
    ('payout', 'alipay', 'gateway'): 'SESSIONHD_ALIPAY_GATEWAY',
    ('logistics', 'kuaidi100', 'key'): 'SESSIONHD_KUAIDI100_KEY',
    ('logistics', 'kuaidi100', 'customer'): 'SESSIONHD_KUAIDI100_CUSTOMER',
    ('logistics', 'kdniao', 'ebusinessId'):
        'SESSIONHD_KDNIAO_EBUSINESS_ID',
    ('logistics', 'kdniao', 'appKey'): 'SESSIONHD_KDNIAO_APP_KEY',
    ('logistics', 'kdniao', 'apiUrl'): 'SESSIONHD_KDNIAO_API_URL',
    ('sms', 'aliyun', 'accessKeyId'): 'SESSIONHD_ALIYUN_SMS_KEY_ID',
    ('sms', 'aliyun', 'accessKeySecret'): 'SESSIONHD_ALIYUN_SMS_KEY_SECRET',
    ('sms', 'aliyun', 'signName'): 'SESSIONHD_ALIYUN_SMS_SIGN_NAME',
    ('sms', 'aliyun', 'templateCode'): 'SESSIONHD_ALIYUN_SMS_TEMPLATE_CODE',
    ('sms', 'aliyun', 'regionId'): 'SESSIONHD_ALIYUN_SMS_REGION_ID',
    ('sms', 'tencent', 'secretId'): 'SESSIONHD_TENCENT_SMS_SECRET_ID',
    ('sms', 'tencent', 'secretKey'): 'SESSIONHD_TENCENT_SMS_SECRET_KEY',
    ('sms', 'tencent', 'sdkAppId'): 'SESSIONHD_TENCENT_SMS_SDK_APP_ID',
    ('sms', 'tencent', 'signName'): 'SESSIONHD_TENCENT_SMS_SIGN_NAME',
    ('sms', 'tencent', 'templateId'): 'SESSIONHD_TENCENT_SMS_TEMPLATE_ID',
}

_PROVIDER_ENV = {
    'payout': 'SESSIONHD_PAYOUT_PROVIDER',
    'logistics': 'SESSIONHD_LOGISTICS_PROVIDER',
    'sms': 'SESSIONHD_SMS_PROVIDER',
}


def _default():
    return {
        'payout': {'provider': 'mock', 'wechat': {}, 'alipay': {}},
        'logistics': {'provider': 'mock', 'kuaidi100': {}, 'kdniao': {}},
        'sms': {'provider': 'mock', 'aliyun': {}, 'tencent': {}},
    }


def load_config():
    """返回三通道完整配置 dict；文件损坏时回退默认并在返回里带 _error。"""
    cfg = _default()
    err = ''
    try:
        with open(CONFIG_PATH, encoding='utf-8') as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            for sec in ('payout', 'logistics', 'sms'):
                data = raw.get(sec)
                if not isinstance(data, dict):
                    continue
                for k, v in data.items():
                    if isinstance(v, dict):
                        cfg[sec].setdefault(k, {}).update(v)
                    else:
                        cfg[sec][k] = v
    except FileNotFoundError:
        pass
    except Exception as e:
        err = 'channels.json 解析失败: %s' % e
    for section, env_name in _PROVIDER_ENV.items():
        env_val = (os.environ.get(env_name) or '').strip()
        if env_val:
            cfg[section]['provider'] = env_val
    for (section, provider, field), env_name in _ENV_MAP.items():
        env_val = (os.environ.get(env_name) or '').strip()
        if env_val:
            cfg[section].setdefault(provider, {})[field] = env_val
    if err:
        cfg['_error'] = err
    return cfg


def section(cfg, name):
    """取某段配置 + 当前 provider 的参数字典，返回 (provider, params)。"""
    sec = cfg.get(name) or {}
    provider = str(sec.get('provider') or 'mock').strip().lower()
    params = sec.get(provider) or {}
    return provider, params if isinstance(params, dict) else {}

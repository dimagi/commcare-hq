"""####### Configuration for CommCareHQ Running in docker #######"""


import os

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'commcarehq',
        'USER': 'commcarehq',
        'PASSWORD': 'commcarehq',
        'HOST': 'postgres',
        'PORT': '5432',
    },
}

USE_PARTITIONED_DATABASE = os.environ.get('USE_PARTITIONED_DATABASE', 'no') == 'yes'
if USE_PARTITIONED_DATABASE:
    DATABASES.update({
        'proxy': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': 'commcarehq_proxy',
            'USER': 'commcarehq',
            'PASSWORD': 'commcarehq',
            'HOST': 'postgres',
            'PORT': '5432',
            'PLPROXY': {
                'PROXY': True,
                'PLPROXY_HOST': 'localhost'
            }
        },
        'p1': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': 'commcarehq_p1',
            'USER': 'commcarehq',
            'PASSWORD': 'commcarehq',
            'HOST': 'postgres',
            'PORT': '5432',
            'PLPROXY': {
                'SHARDS': [0, 1],
            }
        },
        'p2': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': 'commcarehq_p2',
            'USER': 'commcarehq',
            'PASSWORD': 'commcarehq',
            'HOST': 'postgres',
            'PORT': '5432',
            'PLPROXY': {
                'SHARDS': [2, 3],
            }
        },
    })

####### Couch Config ###### noqa: E266
COUCH_DATABASES = {
    'default': {
        # for production this ought to be set to true on your configured couch instance
        'COUCH_HTTPS': False,
        'COUCH_SERVER_ROOT': 'couch:5984',  # 6984 for https couch
        'COUCH_USERNAME': 'admin',
        'COUCH_PASSWORD': 'commcarehq',
        'COUCH_DATABASE_NAME': 'commcarehq'
    }
}

redis_host = 'redis'

redis_cache = {
    'BACKEND': 'django_redis.cache.RedisCache',
    'LOCATION': 'redis://{}:6379/0'.format(redis_host),
    # match production settings
    'REDIS_CLIENT_KWARGS': {
        'health_check_interval': 15,
    },
    # see `settingshelper.update_redis_location_for_tests`
    'TEST_LOCATION': 'redis://{}:6379/1'.format(redis_host),
}

CACHES = {
    'default': redis_cache,
    'redis': redis_cache
}


ELASTICSEARCH_HOST = os.environ.get('ELASTICSEARCH_HOST', 'elasticsearch6')
ELASTICSEARCH_PORT = 9200  # ES 6 port
ELASTICSEARCH_MAJOR_VERSION = 6

S3_BLOB_DB_SETTINGS = {
    "url": "http://garage:3900/",
    # keys created by the garage service; see docker/hq-compose.yml
    "access_key": "GK31c2f218a2e44f485b94239e",
    "secret_key": "b892c0665f0ada8a4755dae98baa3b133590e11dae3bcc1f9d2d1d12b6c1cb2b",
    "config": {
        "connect_timeout": 3,
        "read_timeout": 5,
        # botocore rejects the checksum Garage returns for multipart
        # uploads, so blobs over 8 MB can't be read back without these.
        # https://git.deuxfleurs.fr/Deuxfleurs/garage/issues/1228
        # Options: https://docs.aws.amazon.com/sdkref/latest/guide/feature-dataintegrity.html
        "request_checksum_calculation": "when_required",
        "response_checksum_validation": "when_required",
    },
}

KAFKA_BROKERS = ['kafka:9092']

SHARED_DRIVE_ROOT = '/sharedfiles'

ALLOWED_HOSTS = ['*']
#FIX_LOGGER_ERROR_OBFUSCATION = True

CELERY_BROKER_URL = 'redis://redis:6379/0'
CELERY_TASK_ALWAYS_EAGER = True
CELERY_EAGER_PROPAGATES_EXCEPTIONS = True
INACTIVITY_TIMEOUT = 60 * 24 * 365
SHARED_DRIVE_ROOT = '/sharedfiles'

BASE_ADDRESS = '{}:8000'.format(os.environ.get('HQ_PORT_8000_TCP_ADDR', 'localhost'))


"""######## Email setup ########"""
# email settings: these ones are the custom hq ones
EMAIL_LOGIN = "notifications@dimagi.com"
EMAIL_PASSWORD = "******"
EMAIL_SMTP_HOST = "smtp.gmail.com"
EMAIL_SMTP_PORT = 587
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

"""####### Bitly ########"""

BITLY_OAUTH_TOKEN = None


SECRET_KEY = 'secrettravis'

# No logging

LOCAL_LOGGING_CONFIG = {
    'loggers': {
        '': {
            'level': 'ERROR',
            'handler': 'console',
            'propagate': False,
        },
        'django': {
            'handler': 'console',
            'level': 'ERROR',
            'propagate': False,
        },
        'notify': {
            'level': 'ERROR',
            'handler': 'console',
            'propagate': False,
        },
        'kafka': {
            'level': 'ERROR',
            'handler': 'console',
            'propagate': False,
        },
        'commcare_auth': {
            'level': 'ERROR',
            'handler': 'console',
            'propagate': False,
        }
    }
}

PHONE_TIMEZONES_HAVE_BEEN_PROCESSED = True
PHONE_TIMEZONES_SHOULD_BE_PROCESSED = True

ENABLE_PRELOGIN_SITE = True

TESTS_SHOULD_TRACK_CLEANLINESS = True

# touchforms must be running when this is false or not set
# see also corehq.apps.sms.tests.util.TouchformsTestCase
SKIP_TOUCHFORMS_TESTS = True

UNIT_TESTING = True

PILLOWTOP_MACHINE_ID = 'testhq'

CACHE_REPORTS = True

if os.environ.get("COMMCAREHQ_BOOTSTRAP") == "yes":
    UNIT_TESTING = False
    ADMINS = (('Admin', 'admin@example.com'),)

    COMPRESS_OFFLINE = False

    FORMPLAYER_URL = 'http://formplayer:8080'
    FORMPLAYER_URL_WEBAPPS = 'http://localhost:8080'

    RESTORE_PAYLOAD_DIR_NAME = 'restore'
    SHARED_TEMP_DIR_NAME = 'temp'

BIGCOUCH = True

REPORTING_DATABASES = {
    'default': 'default',
    'ucr': 'default',
    'aaa-data': 'default',
}

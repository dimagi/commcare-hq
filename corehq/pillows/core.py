# TODO add support for microseconds with timezones
DATE_FORMATS_ARR = [
    "yyyy-MM-dd",
    "yyyy-MM-dd'T'HH:mm:ssZZ",
    "yyyy-MM-dd'T'HH:mm:ss.SSSSSS",
    "yyyy-MM-dd'T'HH:mm:ss.SSSSSS'Z'",
    "yyyy-MM-dd'T'HH:mm:ss'Z'",
    "yyyy-MM-dd'T'HH:mm:ssZ",
    "yyyy-MM-dd'T'HH:mm:ssZZ'Z'",
    "yyyy-MM-dd'T'HH:mm:ss.SSSZZ",
    "yyyy-MM-dd'T'HH:mm:ss",
    "yyyy-MM-dd' 'HH:mm:ss",
    "yyyy-MM-dd' 'HH:mm:ss.SSSSSS",
    "mm/dd/yy' 'HH:mm:ss",
]

DATE_FORMATS_STRING = '||'.join(DATE_FORMATS_ARR)

# Elasticsearch 7+ reads date formats as java.time patterns, not Joda. These
# accept the same values as DATE_FORMATS_STRING does on ES6 (tested on 7.17,
# 8.19 and 9.5), except the buggy "mm/dd/yy" pattern (minutes/days), plus
# 9-digit fractions and isoformat() with microseconds and an offset.
ES9_DATE_FORMATS_STRING = (
    "date_optional_time"
    "||yyyy-MM-dd' 'HH:mm:ss[.SSSSSS][.SSS]"
    "||yyyy-MM-dd'T'HH:mm:ssXXX'Z'"
)

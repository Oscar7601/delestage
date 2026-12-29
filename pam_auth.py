import ctypes

PAM_SUCCESS = 0
PAM_OPEN_ERR = 1
PAM_SYMBOL_ERR = 2
PAM_SERVICE_ERR = 3
PAM_SYSTEM_ERR = 4
PAM_BUF_ERR = 5
PAM_CONV_ERR = 19
PAM_PROMPT_ECHO_OFF = 1
PAM_PROMPT_ECHO_ON = 2
PAM_ERROR_MSG = 3
PAM_TEXT_INFO = 4


class PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_char_p), ("resp_retcode", ctypes.c_int)]


ConvFunction = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(PamMessage)),
    ctypes.POINTER(ctypes.POINTER(PamResponse)),
    ctypes.c_void_p,
)


class PamConv(ctypes.Structure):
    _fields_ = [("conv", ConvFunction), ("appdata_ptr", ctypes.c_void_p)]


def _prompt_value(style, username_bytes, password_bytes):
    if style == PAM_PROMPT_ECHO_OFF:
        return password_bytes
    if style == PAM_PROMPT_ECHO_ON:
        return username_bytes
    return None


def authenticate(password, username="delestage"):
    if username != "delestage" or not isinstance(password, str) or not password:
        return False
    try:
        libpam = ctypes.CDLL("libpam.so.0")
        libc = ctypes.CDLL(None)
    except OSError:
        return False
    libc.calloc.restype = ctypes.c_void_p
    libc.calloc.argtypes = [ctypes.c_size_t, ctypes.c_size_t]
    libc.strdup.restype = ctypes.c_void_p
    libc.strdup.argtypes = [ctypes.c_char_p]
    password_bytes = password.encode("utf-8")
    username_bytes = username.encode("utf-8")

    @ConvFunction
    def converse(number, messages, responses, appdata):
        if number <= 0:
            return PAM_CONV_ERR
        memory = libc.calloc(number, ctypes.sizeof(PamResponse))
        if not memory:
            return PAM_BUF_ERR
        response_array = ctypes.cast(memory, ctypes.POINTER(PamResponse))
        for index in range(number):
            style = messages[index].contents.msg_style
            value_bytes = _prompt_value(style, username_bytes, password_bytes)
            if value_bytes is None:
                response_array[index].resp = None
                response_array[index].resp_retcode = 0
                continue
            value = libc.strdup(value_bytes)
            if not value:
                return PAM_BUF_ERR
            response_array[index].resp = ctypes.cast(value, ctypes.c_char_p)
            response_array[index].resp_retcode = 0
        responses[0] = response_array
        return PAM_SUCCESS

    libpam.pam_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PamConv), ctypes.POINTER(ctypes.c_void_p)]
    libpam.pam_start.restype = ctypes.c_int
    libpam.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_authenticate.restype = ctypes.c_int
    libpam.pam_acct_mgmt.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_acct_mgmt.restype = ctypes.c_int
    libpam.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
    libpam.pam_end.restype = ctypes.c_int
    for service in (b"common-auth", b"login"):
        conversation = PamConv(conv=converse, appdata_ptr=None)
        handle = ctypes.c_void_p()
        try:
            result = libpam.pam_start(service, username_bytes, ctypes.byref(conversation), ctypes.byref(handle))
            if result != PAM_SUCCESS:
                continue
            result = libpam.pam_authenticate(handle, 0)
            if result == PAM_SUCCESS:
                result = libpam.pam_acct_mgmt(handle, 0)
            if result == PAM_SUCCESS:
                return True
        finally:
            if handle.value:
                libpam.pam_end(handle, 0)
    return False

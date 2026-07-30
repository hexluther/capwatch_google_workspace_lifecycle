# utils/auth_user.py

from flask_login import UserMixin

class AdminUser(UserMixin):
    def __init__(self, email, picture=None):
        """
        email: the user's email address (used as the unique ID)
        picture: URL of the user's profile picture (if any)
        """
        self.id = email
        self.email = email
        self.picture = picture

    def get_id(self):
        return self.email

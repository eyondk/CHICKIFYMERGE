from django.shortcuts import render
import logging

# Create your views here.
logger = logging.getLogger('Chickweb')

def index(request):
    return render(request,"coop/landing.html")